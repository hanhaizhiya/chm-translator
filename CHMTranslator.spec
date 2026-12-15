# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['启动CHM翻译助手.pyw'],
    pathex=[],
    binaries=[],
    datas=[('htmlhelp', 'htmlhelp')],
    hiddenimports=['chm_translator.engines.base', 'chm_translator.engines.ollama', 'chm_translator.engines.openai_compat'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='CHMTranslator',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='CHMTranslator',
)
