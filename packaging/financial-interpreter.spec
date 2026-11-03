from pathlib import Path
import ssl

from PyInstaller.utils.hooks import collect_submodules


ROOT = Path(SPECPATH).resolve().parent
HIDDEN_IMPORTS = collect_submodules("webview") + ["CoreML", "Quartz", "Vision", "Security"]
DATAS = [
    (
        str(ROOT / "src" / "financial_interpreter" / "static"),
        str(Path("financial_interpreter") / "static"),
    ),
    (str(ROOT / "src" / "financial_interpreter" / "resources"), "financial_interpreter/resources"),
    (
        str(ROOT / "src" / "financial_interpreter" / "infrastructure" / "migrations" / "*.sql"),
        str(Path("financial_interpreter") / "infrastructure" / "migrations"),
    ),
]

# This Python runtime loads its additional certificate policy from beside ssl.py.
# Preserve that policy when freezing; SSLContext creation otherwise fails before TLS.
ssl_policy = Path(ssl.__file__).with_name("codex-rejected-cas.pem")
if ssl_policy.is_file():
    DATAS.append((str(ssl_policy), "."))


a = Analysis(
    [str(ROOT / "src" / "financial_interpreter" / "entrypoints" / "desktop.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=DATAS,
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Financial Interpreter",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    a.zipfiles,
    strip=False,
    upx=False,
    name="Financial Interpreter",
)
BUNDLE(
    coll,
    name="Financial Interpreter.app",
    icon=str(ROOT / "assets" / "financial-interpreter.icns"),
    bundle_identifier="com.sofiarodfer.financialinterpreter",
)
