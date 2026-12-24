# PyInstaller recipe for a self-contained Raid Builder (no Python needed to run it).
# Build with Build_Windows_EXE.bat (or the GitHub workflow); output: dist/Raid_Builder(.exe)
#
# Environment switches (all optional):
#   RB_ONEDIR=1                  build a folder instead of one file (starts faster)
#   RB_SAVE_WCL_CREDENTIALS=0    leave out the marker that lets the app remember the
#                                Warcraft Logs client ID/secret on each computer
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

root = Path(SPECPATH).resolve().parent  # noqa: F821  (SPECPATH is provided by PyInstaller)
app = root / "app"

datas, binaries, hiddenimports = [], [], sorted(p.stem for p in app.glob("*.py"))
for package in ("ortools", "tzdata", "PIL", "cryptography", "google.protobuf"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

for name in ("config.json", "buffs.json"):
    datas.append((str(root / "config" / name), "config"))
marker = root / "dev" / "dev_wcl_credentials.enabled"
if marker.is_file() and os.environ.get("RB_SAVE_WCL_CREDENTIALS", "1") != "0":
    datas.append((str(marker), "dev"))

analysis = Analysis(  # noqa: F821
    [str(app / "raid_gui.py")],
    pathex=[str(app)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["matplotlib", "IPython", "pytest", "notebook"],
)
archive = PYZ(analysis.pure)  # noqa: F821

if os.environ.get("RB_ONEDIR") == "1":
    exe = EXE(  # noqa: F821
        archive,
        analysis.scripts,
        [],
        exclude_binaries=True,
        name="Raid_Builder",
        console=False,
        upx=False,
    )
    COLLECT(exe, analysis.binaries, analysis.datas, name="Raid_Builder", upx=False)  # noqa: F821
else:
    EXE(  # noqa: F821
        archive,
        analysis.scripts,
        analysis.binaries,
        analysis.datas,
        [],
        name="Raid_Builder",
        console=False,
        upx=False,
    )
