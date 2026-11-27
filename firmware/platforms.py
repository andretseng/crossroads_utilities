#!/usr/bin/env python3
"""platforms.py — compiler-family table for struct_layout (D10).

One table keyed by compiler *family* (derived from the compiler file name, never from the chip)
maps to the measurement properties the front end needs:

* ``family_kind`` -- which back end drives the compiler (``"clang"`` or ``"ti_legacy"``);
* ``unit`` -- the size unit the compiler reports (``"byte"`` or ``"word16"``);
* ``endian`` -- the target endianness (informational; all supported targets are little-endian).

``for_compiler(path)`` decides the family from the compiler file name so the front end never has
to know the compiler-specific details itself.
"""
from __future__ import annotations

from pathlib import Path
import re

# family token -> measurement properties.
_PLATFORMS = {
    # clang family: -Xclang -fdump-record-layouts, byte units.
    "armllvm": {"family_kind": "clang", "unit": "byte", "endian": "little"},
    "tiarmclang": {"family_kind": "clang", "unit": "byte", "endian": "little"},
    "c29": {"family_kind": "clang", "unit": "byte", "endian": "little"},
    # TI legacy: -g -k DWARF in the .asm, word16 (or byte) units.
    "c2000": {"family_kind": "ti_legacy", "unit": "word16", "endian": "little"},
    "cl2000": {"family_kind": "ti_legacy", "unit": "word16", "endian": "little"},
    "c7000": {"family_kind": "ti_legacy", "unit": "byte", "endian": "little"},
    "cl7x": {"family_kind": "ti_legacy", "unit": "byte", "endian": "little"},
    "pru": {"family_kind": "ti_legacy", "unit": "byte", "endian": "little"},
    "clpru": {"family_kind": "ti_legacy", "unit": "byte", "endian": "little"},
    "arm": {"family_kind": "ti_legacy", "unit": "byte", "endian": "little"},
    "armcl": {"family_kind": "ti_legacy", "unit": "byte", "endian": "little"},
    # GNU host/cross compilers (gcc, cc, arm-none-eabi-gcc, any *-gcc): preprocess like clang.
    "gnu": {"family_kind": "gnu", "unit": "byte", "endian": "little"},
}

# compiler file name -> family token, so a raw compiler path resolves straight to a platform.
_FAMILY_BY_NAME = {
    "tiarmclang": "armllvm",
    "c29clang": "c29",
    "cl2000": "c2000",
    "cl7x": "c7000",
    "cl6x": "c6000",
    "clpru": "pru",
    "armcl": "arm",
    "gcc": "gnu",
    "cc": "gnu",
}


def for_compiler(path: str) -> dict:
    """Return the platform table for the compiler at ``path`` (decided from its file name).

    Raises ``KeyError`` for a compiler whose family is not in the table -- the front end turns this
    into an ASK USER / exit 3, never a guess."""
    name = Path(path).name.lower().removesuffix(".exe")
    # A cross toolchain name ends in ``-gcc`` (e.g. ``arm-none-eabi-gcc``); treat any such name as
    # GNU. Otherwise match the exact known name.
    if name == "gcc" or name.endswith("-gcc") or re.fullmatch(r"(?:.*-)?gcc(?:-[0-9][A-Za-z0-9._-]*)?", name):
        family = "gnu"
    else:
        family = _FAMILY_BY_NAME.get(name, name)
    try:
        return _PLATFORMS[family]
    except KeyError:
        raise KeyError("no platform table for compiler %r (family %r)" % (path, family)) from None


def ast_compiler(compiler: str, args: list[str]):
    """Choose the AST frontend and adapt GNU flags for TI's LLVM frontend.

    Returns (compiler, flags, backend). GNU builds use an installed TI armclang and its
    target triple. GCC built-in include directories are added as system includes.
    """
    platform = for_compiler(compiler)
    if platform["family_kind"] == "clang":
        return compiler, list(args), platform["family_kind"]
    if platform["family_kind"] != "gnu":
        raise RuntimeError(f"AST tools are not available for compiler family {platform['family_kind']} ({Path(compiler).name})")
    import os
    import shutil
    import subprocess
    root = Path.home() / "ti"
    candidates = sorted(root.glob("*/ccs/tools/compiler/ti-cgt-armllvm_*/bin/tiarmclang"))
    ast_compiler = os.environ.get("TIARMCLANG") or (str(candidates[-1]) if candidates else shutil.which("tiarmclang"))
    if not ast_compiler or not Path(ast_compiler).is_file():
        raise RuntimeError("AST tools: this gcc build could not be parsed by tiarmclang: executable not found")
    # gcc only warns about these; clang's error stopped the whole AST dump (escape32 MSPM0 config.c 2026-11-27)
    args = [*args, "-Wno-error=incompatible-pointer-types", "-Wno-error=int-conversion", "-Wno-error=implicit-function-declaration"]
    march = next((x.split("=",1)[1] for x in args if x.startswith("-march=")), "")
    target = {"armv6-m": "thumbv6m-ti-none-eabi"}.get(march)
    if not target:
        raise RuntimeError(f"AST tools: this gcc build could not be parsed by tiarmclang: unsupported target architecture {march or '(unspecified)'}")
    builtins=[]
    try:
        p=subprocess.run([compiler,"-E","-v","-x","c","/dev/null"],capture_output=True,text=True,timeout=30)
        in_paths=False
        for line in p.stderr.splitlines():
            if "#include <...> search starts here:" in line: in_paths=True; continue
            if "End of search list." in line: in_paths=False; continue
            if in_paths and line.strip(): builtins += ["-isystem",line.strip()]
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"AST tools: this gcc build could not be parsed by tiarmclang: cannot read GCC include paths ({exc})") from None
    drop_prefix=("-march=","-mfloat-abi=","-gstrict-dwarf","-gdwarf")
    flags=[x for x in args if x != "-mthumb" and x != "-fsingle-precision-constant" and not x.startswith(drop_prefix)]
    flags=["--target="+target,"-mthumb","-Wno-int-conversion",*flags,*builtins]
    return ast_compiler,flags,"tiarmclang-on-gcc-flags"
