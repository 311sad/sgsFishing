# -*- coding: utf-8 -*-
"""构建 Windows 免安装压缩包（PyInstaller --onedir → release/sgsFishing-<ver>-win64.zip）。

用法：
    .venv\\Scripts\\python.exe -m pip install -r requirements-build.txt
    .venv\\Scripts\\python.exe build_release.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from main import APP_VERSION

RELEASE_VERSION = os.environ.get('RELEASE_TAG', '').strip() or APP_VERSION

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / 'dist'
BUILD_DIR = ROOT / 'build'
RELEASE_DIR = ROOT / 'release'
APP_NAME = 'sgsFishing'

EXCLUDED_MODULES = (
    'pytest',
    '_pytest',
    'tkinter',
    'matplotlib',
    'scipy',
    'PIL',
    'unittest',
    'pydoc',
    'doctest',
    'xmlrpc',
)


def build_onedir() -> Path:
    cmd = [
        sys.executable,
        '-m',
        'PyInstaller',
        '--noconfirm',
        '--clean',
        '--onedir',
        '--console',
        '--log-level',
        'WARN',
        '--name',
        APP_NAME,
        '--add-data',
        f'{ROOT / "assets"};assets',
        '--add-data',
        f'{ROOT / "config.example.yaml"};.',
    ]
    for mod in EXCLUDED_MODULES:
        cmd.extend(['--exclude-module', mod])
    cmd.append(str(ROOT / 'main.py'))

    print('[BUILD] Running PyInstaller (--onedir --console)...', flush=True)
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    out_dir = DIST_DIR / APP_NAME
    if not (out_dir / f'{APP_NAME}.exe').is_file():
        raise RuntimeError(f'打包输出缺失：{out_dir / (APP_NAME + ".exe")}')

    # 将面向用户的参考配置与说明复制到 .exe 同级目录，解压即见
    for extra in ('config.example.yaml', 'README.md', 'LICENSE'):
        src = ROOT / extra
        if src.is_file():
            shutil.copy2(src, out_dir / extra)

    return out_dir


def package_zip(out_dir: Path) -> Path:
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = RELEASE_DIR / f'{APP_NAME}-{RELEASE_VERSION}-win64.zip'
    if zip_path.exists():
        zip_path.unlink()

    file_count = 0
    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(out_dir.rglob('*')):
            if file_path.is_file():
                arcname = Path(APP_NAME) / file_path.relative_to(out_dir)
                zf.write(file_path, arcname.as_posix())
                file_count += 1

    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f'[OK] 成品目录：{out_dir}', flush=True)
    print(f'[OK] 成品压缩包：{zip_path}（{file_count} 个文件，{size_mb:.2f} MB）', flush=True)
    return zip_path


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            try:
                stream.reconfigure(encoding='utf-8', errors='replace')
            except Exception:
                pass
    out_dir = build_onedir()
    package_zip(out_dir)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
