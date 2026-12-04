"""Install one of the skill's sample controllers into Hummingbot's controllers folder.

    python install_controller.py --list
    python install_controller.py meteora_reshaper
    python install_controller.py meteora_damm_trending --replace
    python install_controller.py meteora_pro_ladder

The DLMM Pro samples (``meteora_pro_*``) share ``meteora_pro_base.py``, which is
installed beside any of them.

Hummingbot loads a controller from ``controllers/<controller_type>/<controller_name>.py``,
so a sample controller has to be copied there before a config can name it. The samples
are ``generic`` controllers. An existing file with different contents is left alone
unless --replace is given.
"""

import argparse
import shutil
from pathlib import Path

import _common

SAMPLES = Path(__file__).resolve().parents[1] / "references" / "controllers"
DESTINATION = _common.REPO_ROOT / "controllers" / "generic"


#: Shared code the DLMM Pro samples import: installed with them, not a controller.
PRO_BASE = "meteora_pro_base"


def samples() -> list[str]:
    return sorted(path.stem for path in SAMPLES.glob("*.py") if path.stem != PRO_BASE)


def install(source: Path, dest: Path, replace: bool) -> None:
    target = dest / source.name
    if target.exists():
        if target.read_bytes() == source.read_bytes():
            print(f"{target} is already current")
            return
        if not replace:
            raise SystemExit(f"{target} exists and differs from the skill's copy: pass --replace to overwrite it")
    shutil.copyfile(source, target)
    print(f"Installed {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("name", nargs="?", help="sample controller name, without .py")
    parser.add_argument("--list", action="store_true", help="list the sample controllers")
    parser.add_argument("--replace", action="store_true", help="overwrite an installed copy that differs")
    parser.add_argument("--dest", type=Path, default=DESTINATION, help="controllers folder to install into")
    args = parser.parse_args()

    if args.list or not args.name:
        for name in samples():
            installed = args.dest / f"{name}.py"
            source = SAMPLES / f"{name}.py"
            if not installed.exists():
                state = "not installed"
            elif installed.read_bytes() == source.read_bytes():
                state = "installed, current"
            else:
                state = "installed, differs from the skill's copy"
            print(f"{name:<28}{state}")
        return

    if args.name not in samples():
        raise SystemExit(f"No sample controller {args.name!r}: the samples are {', '.join(samples())}")
    if not args.dest.is_dir():
        raise SystemExit(f"{args.dest} is not a folder")
    if args.name.startswith("meteora_pro_"):
        install(SAMPLES / f"{PRO_BASE}.py", args.dest, args.replace)
    install(SAMPLES / f"{args.name}.py", args.dest, args.replace)
    print(f"Use it with controller_type: generic and controller_name: {args.name}")


if __name__ == "__main__":
    main()
