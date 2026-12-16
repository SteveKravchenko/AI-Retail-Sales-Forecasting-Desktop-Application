# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the bundled forecasting service.

Build from the ``backend`` folder:

    pyinstaller packaging/RetailForecastApi.spec --noconfirm --clean

The result is ``dist/RetailForecastApi/`` (a one-folder build: faster to
start than a one-file build because nothing is unpacked at launch). The
installer copies that folder to ``<install dir>\\backend`` where the desktop
application finds and starts ``RetailForecastApi.exe``.
"""

import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata


def optional(collect, package):
    """Collect from a package that only some versions of the dependencies install."""
    try:
        return collect(package)
    except Exception:  # noqa: BLE001 - PyInstaller raises different errors for missing packages
        return []


backend_dir = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 (SPECPATH is set by PyInstaller)

hiddenimports = [
    *collect_submodules("app"),
    *collect_submodules("uvicorn"),
    "pymysql",
    "cryptography",
    "sqlalchemy.dialects.mysql.pymysql",
    "sqlalchemy.dialects.sqlite.pysqlite",
    "python_multipart",
    "multipart",
]

datas = [
    # Prophet's compiled Stan model and the CmdStan runtime it ships with.
    *collect_data_files("prophet"),
    *collect_data_files("cmdstanpy"),
    # transformers checks the versions of these packages at import time.
    *copy_metadata("torch"),
    *copy_metadata("transformers"),
    *copy_metadata("tokenizers"),
    *copy_metadata("safetensors"),
    *copy_metadata("huggingface_hub"),
    *copy_metadata("tqdm"),
    *copy_metadata("regex"),
    *copy_metadata("filelock"),
    *copy_metadata("numpy"),
    *copy_metadata("packaging"),
    *copy_metadata("pyyaml"),
    *copy_metadata("prophet"),
    # transformers 5 imports "kernels", which reads python_depends.json at import time.
    *optional(collect_data_files, "kernels"),
    *optional(copy_metadata, "kernels"),
]

a = Analysis(  # noqa: F821
    [os.path.join(backend_dir, "run_server.py")],
    pathex=[backend_dir],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "plotly",
        "IPython",
        "jupyter",
        "notebook",
        "pytest",
        "ruff",
    ],
    noarchive=False,
)

# CmdStan's TBB source tree (headers, docs, build scripts) is only needed to compile new Stan models. Prophet runs
# its prebuilt model with the TBB runtime in stan/lib/stan_math/lib/tbb, so leave the sources out: they add 600
# files whose deeply nested paths exceed the 260-character limit of the installer compiler.
a.datas = [entry for entry in a.datas if "tbb_2020" not in entry[0].replace("\\", "/")]

pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="RetailForecastApi",
    console=True,  # the desktop app starts it hidden and captures its output
    icon=os.path.join(backend_dir, "..", "desktop", "src", "RetailForecast.Desktop", "Assets", "app.ico"),
    upx=False,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="RetailForecastApi",
)
