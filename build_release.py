"""
自動化打包腳本：使用 PyInstaller (--onedir) 建置免安裝 Windows x64 交付包 (SPEC v1.3.0)。
產出位置：release/SftpDeployTool/
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path


def build_release() -> None:
    root_dir = Path(__file__).resolve().parent
    dist_dir = root_dir / "dist"
    build_dir = root_dir / "build"
    release_root = root_dir / "release"
    target_pkg_dir = release_root / "SftpDeployTool"

    # 清理舊的建置與交付目錄
    for d in (dist_dir, build_dir, release_root):
        if d.exists():
            shutil.rmtree(d)

    static_src = root_dir / "app" / "static"
    add_data_arg = f"{static_src};app/static"

    excluded_modules = [
        "numpy",
        "pandas",
        "polars",
        "pyarrow",
        "PIL",
        "cv2",
        "pygame",
        "customtkinter",
        "tkinter",
        "yt_dlp",
        "bs4",
        "beautifulsoup4",
        "curl_cffi",
        "pytest",
    ]
    exclude_args: list[str] = []
    for mod in excluded_modules:
        exclude_args.extend(["--exclude-module", mod])

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--console",
        "--name",
        "SftpDeployTool",
        "--contents-directory",
        "_internal",
        "--add-data",
        add_data_arg,
        *exclude_args,
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.protocols",
        "--hidden-import",
        "uvicorn.protocols.http",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.lifespan",
        "--hidden-import",
        "uvicorn.lifespan.on",
        str(root_dir / "main.py"),
    ]

    print("[1/3] 正在執行 PyInstaller 打包 SftpDeployTool.exe ...")
    subprocess.run(cmd, cwd=str(root_dir), check=True)

    print("[2/3] 正在組裝交付目錄 release/SftpDeployTool/ ...")
    release_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(dist_dir / "SftpDeployTool", target_pkg_dir)

    # 建立初始設定檔與 logs/deployments 目錄 (schemaVersion: 4)
    (target_pkg_dir / "appsettings.json").write_text(
        json.dumps({"schemaVersion": 4, "httpPort": 18080}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (target_pkg_dir / "servers.json").write_text(
        json.dumps({"schemaVersion": 4, "servers": []}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (target_pkg_dir / "deployments.json").write_text(
        json.dumps({"schemaVersion": 4, "deploymentProfiles": []}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (target_pkg_dir / "logs" / "deployments").mkdir(parents=True, exist_ok=True)

    # 複製操作與風險說明文件
    shutil.copy2(root_dir / "README.md", target_pkg_dir / "README.md")

    # 同時建立範例設定參考檔 examples/
    examples_dir = target_pkg_dir / "examples"
    examples_dir.mkdir(parents=True, exist_ok=True)
    (examples_dir / "appsettings.example.json").write_text(
        json.dumps({"schemaVersion": 4, "httpPort": 18080}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (examples_dir / "servers.example.json").write_text(
        json.dumps(
            {
                "schemaVersion": 4,
                "servers": [
                    {
                        "id": "srv-jump-fa5edldt",
                        "name": "FA5EDLDT (SSH 跳板機)",
                        "host": "fa5edldt",
                        "port": 22,
                        "username": "deploy",
                        "passwordBase64": "dGVzdC1wYXNzd29yZA==",
                        "weblogic": {
                            "adminUrl": "",
                            "username": "",
                            "passwordBase64": "",
                            "restVersion": "12.2.1.3.0",
                        },
                        "jumpHost": {
                            "enabled": False,
                            "jumpServerId": "",
                            "tunnelWeblogic": False,
                        },
                    },
                    {
                        "id": "server-test-01",
                        "name": "FA5EDAPB (WebLogic AP Server)",
                        "host": "fa5edapb",
                        "port": 22,
                        "username": "weblogic",
                        "passwordBase64": "dGVzdC1wYXNzd29yZA==",
                        "weblogic": {
                            "adminUrl": "http://fa5edapb:7001",
                            "username": "system",
                            "passwordBase64": "aWFtdGVzdGluZzEyMw==",
                            "restVersion": "12.2.1.3.0",
                        },
                        "jumpHost": {
                            "enabled": True,
                            "jumpServerId": "srv-jump-fa5edldt",
                            "tunnelWeblogic": False,
                        },
                    },
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (examples_dir / "deployments.example.json").write_text(
        json.dumps(
            {
                "schemaVersion": 4,
                "deploymentProfiles": [
                    {
                        "id": "profile-weblogic-multi-ap",
                        "name": "PMCForcastSystem (WebLogic 多 AP)",
                        "mode": "weblogic",
                        "serverId": "server-test-01",
                        "weblogic": {
                            "localPath": "D:\\Build\\PMCForcastSystemEAR.ear",
                            "redeployEnabled": True,
                            "uploadMode": "auto",
                            "autoStartOnDeploy": True,
                            "remotePathTemplate": "/product/WLS12214_domain/servers/AdminServer/upload/PMCForcastSystemEAR_{ap}.ear/app/PMCForcastSystemEAR_{ap}.ear",
                            "appNameTemplate": "PMCForcastSystemEAR_{ap}",
                            "timeoutSeconds": 300,
                            "redeployPath": "/management/weblogic/{version}/edit/appDeployments/{app}/redeploy",
                            "deployPath": "/management/weblogic/{version}/edit/appDeployments",
                            "startPath": "/management/weblogic/{version}/domainRuntime/deploymentManager/appDeploymentRuntimes/{app}/start",
                            "requestBodyJson": "",
                            "apTargets": [
                                {
                                    "id": "ap-7011",
                                    "apCode": "7011",
                                    "remotePath": "/product/WLS12214_domain/servers/AdminServer/upload/PMCForcastSystemEAR_7011.ear/app/PMCForcastSystemEAR_7011.ear",
                                    "appName": "PMCForcastSystemEAR_7011",
                                    "targets": "test1",
                                },
                                {
                                    "id": "ap-7013",
                                    "apCode": "7013",
                                    "remotePath": "/product/WLS12214_domain/servers/AdminServer/upload/PMCForcastSystemEAR_7013.ear/app/PMCForcastSystemEAR_7013.ear",
                                    "appName": "PMCForcastSystemEAR_7013",
                                    "targets": "test2",
                                },
                            ],
                        },
                    },
                    {
                        "id": "profile-test-app",
                        "name": "Test App 一般檔案佈署",
                        "mode": "standard",
                        "serverId": "server-test-01",
                        "files": [
                            {
                                "id": "file-01",
                                "localPath": "C:\\Build\\App.Test.jar",
                                "remotePath": "/opt/test-app/App.jar",
                            },
                            {
                                "id": "file-02",
                                "localPath": "C:\\Build\\mapping.csv",
                                "remotePath": "/opt/test-app/mapping.csv",
                            },
                        ],
                    },
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    print("[3/3] 正在壓縮可攜式交付包 release/SftpDeployTool-win64.zip ...")
    shutil.make_archive(
        str(release_root / "SftpDeployTool-win64"),
        "zip",
        root_dir=str(release_root),
        base_dir="SftpDeployTool",
    )

    # 清理暫存 build 與 dist 目錄，保持工作區整潔
    for d in (dist_dir, build_dir):
        if d.exists():
            shutil.rmtree(d)
    spec_file = root_dir / "SftpDeployTool.spec"
    if spec_file.exists():
        spec_file.unlink()

    print(f"\n打包完成！交付目錄：{target_pkg_dir}")


if __name__ == "__main__":
    build_release()
