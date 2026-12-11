"""Static check of the Windows package: does every DLL that a .pyd/.dll/.exe imports resolve inside the package
or to a DLL that every Windows 10/11 x64 has? Reads the PE import tables only (no Windows needed), so the
same check runs on the build machine, in CI and on the closed PC.

How Python finds an extension's DLLs (3.8+): the folder of the module, the folder of python.exe, System32,
and folders the package adds with os.add_dll_directory (wheels repaired by delvewheel put theirs in
<name>.libs\\). PATH is not searched. The check follows the same rules.
"""
from __future__ import annotations

import struct
from pathlib import Path

# Present on every supported Windows 10/11 x64 (System32). msvcp140*, vcruntime140*, concrt140 and vcomp140
# are NOT here on purpose: they come from the Visual C++ Redistributable, which a PC may not have.
SYSTEM = {n.lower() for n in """
kernel32.dll kernelbase.dll ntdll.dll user32.dll gdi32.dll gdiplus.dll advapi32.dll shell32.dll shlwapi.dll
ole32.dll oleaut32.dll comctl32.dll comdlg32.dll ws2_32.dll wsock32.dll winmm.dll version.dll bcrypt.dll
bcryptprimitives.dll crypt32.dll ncrypt.dll secur32.dll sspicli.dll rpcrt4.dll setupapi.dll cfgmgr32.dll
dbghelp.dll dbgeng.dll psapi.dll iphlpapi.dll userenv.dll netapi32.dll winhttp.dll wininet.dll urlmon.dll
imm32.dll msimg32.dll usp10.dll dwrite.dll d2d1.dll d3d9.dll d3d11.dll d3d12.dll dxgi.dll dxcore.dll
d3dcompiler_47.dll dcomp.dll uxtheme.dll dwmapi.dll mf.dll mfplat.dll mfreadwrite.dll mfuuid.dll
propsys.dll powrprof.dll wtsapi32.dll winspool.drv mpr.dll normaliz.dll ucrtbase.dll msvcrt.dll
opengl32.dll glu32.dll avrt.dll mscoree.dll wintrust.dll hid.dll windowscodecs.dll shcore.dll
""".split()}

# Shipped inside python-3.x-embed-amd64.zip, next to python.exe.
EMBEDDABLE = {"python3.dll", "vcruntime140.dll", "vcruntime140_1.dll", "libffi-8.dll", "libcrypto-3.dll",
              "libssl-3.dll", "sqlite3.dll"}


def _rva_to_off(rva: int, sections) -> int | None:
    for va, vsize, raw, rsize in sections:
        if va <= rva < va + max(vsize, rsize):
            return raw + (rva - va)
    return None


def _cstr(data: bytes, off: int) -> str:
    end = data.find(b"\0", off)
    return data[off:end].decode("ascii", "replace")


def imports(path) -> dict:
    """{'machine': 'x64'|..., 'imports': [...], 'delay': [...]} from the PE file's import directories."""
    data = Path(path).read_bytes()
    if data[:2] != b"MZ":
        raise ValueError("PE 아님")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise ValueError("PE 서명 없음")
    machine, nsec, _, _, _, optsize, _ = struct.unpack_from("<HHIIIHH", data, pe + 4)
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    dd = opt + (112 if magic == 0x20B else 96)
    ndirs = struct.unpack_from("<I", data, dd - 4)[0]
    dirs = [struct.unpack_from("<II", data, dd + 8 * i) for i in range(min(ndirs, 16))]
    sections = []
    sh = opt + optsize
    for i in range(nsec):
        vsize, va, rsize, raw = struct.unpack_from("<IIII", data, sh + 40 * i + 8)
        sections.append((va, vsize, raw, rsize))
    out = {"machine": {0x8664: "x64", 0x14C: "x86", 0xAA64: "arm64"}.get(machine, hex(machine)),
           "imports": [], "delay": []}
    if len(dirs) > 1 and dirs[1][0]:
        off = _rva_to_off(dirs[1][0], sections)
        while off is not None and off + 20 <= len(data):
            name_rva = struct.unpack_from("<I", data, off + 12)[0]
            if not name_rva:
                break
            noff = _rva_to_off(name_rva, sections)
            if noff is not None:
                out["imports"].append(_cstr(data, noff))
            off += 20
    if len(dirs) > 13 and dirs[13][0]:
        off = _rva_to_off(dirs[13][0], sections)
        while off is not None and off + 32 <= len(data):
            name_rva = struct.unpack_from("<I", data, off + 4)[0]
            if not name_rva:
                break
            noff = _rva_to_off(name_rva, sections)
            if noff is not None:
                out["delay"].append(_cstr(data, noff))
            off += 32
    return out


def _is_system(name: str) -> bool:
    n = name.lower()
    return n in SYSTEM or n.startswith(("api-ms-win-", "ext-ms-"))


def check(root, python_dir=None, assume_embeddable: bool = False) -> dict:
    """Every PE file under root; imports that are neither in the package nor system DLLs are 'unresolved'.
    assume_embeddable: count the DLLs the Python embeddable zip ships as present (for a check on a folder
    built without the real zip)."""
    root = Path(root)
    pydir = Path(python_dir) if python_dir else root / "python"
    pe_files = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in (".pyd", ".dll", ".exe")]
    names_in = {}
    for p in pe_files:
        names_in.setdefault(p.name.lower(), []).append(p)
    libs_dirs = [d for d in root.rglob("*.libs") if d.is_dir()]
    unresolved, delay_missing, non_x64, checked, errors = [], [], [], 0, []
    for p in sorted(pe_files):
        try:
            info = imports(p)
        except (ValueError, struct.error) as e:
            errors.append({"file": p.relative_to(root).as_posix(), "error": str(e)})
            continue
        checked += 1
        if info["machine"] != "x64":
            non_x64.append(p.relative_to(root).as_posix())
        search = [p.parent, pydir, *libs_dirs]
        for kind, names in (("import", info["imports"]), ("delay", info["delay"])):
            for n in names:
                low = n.lower()
                if _is_system(low) or any((d / n).exists() or (d / low).exists() for d in search):
                    continue
                if assume_embeddable and low in EMBEDDABLE | {"python314.dll", "python313.dll"}:
                    continue
                if low in names_in and any(q.parent in search for q in names_in[low]):
                    continue
                row = {"file": p.relative_to(root).as_posix(), "needs": n,
                       "elsewhere_in_package": [q.relative_to(root).as_posix() for q in names_in.get(low, [])]}
                (unresolved if kind == "import" else delay_missing).append(row)
    return {"ok": not unresolved and not non_x64 and not errors, "pe_files": checked, "unresolved": unresolved,
            "delay_load_missing": delay_missing, "non_x64": non_x64, "errors": errors,
            "system_dlls_assumed": "Windows 10/11 x64 기본 DLL과 api-ms-win-* (UCRT 포함). VC++ 재배포 DLL은 묶음 안에 있어야 함"}
