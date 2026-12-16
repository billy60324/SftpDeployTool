"""FastAPI 路由、統一錯誤處理與內嵌靜態前端資源服務 (SPEC v1.3.0)。"""

from __future__ import annotations

import os
import signal
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.errors import AppError, ErrorCode
from app.job_manager import JobManager
from app.models import DEFAULT_WEBLOGIC_REST_VERSION, ProfileMode, WeblogicDeployAction
from app.paths import get_base_dir, get_static_dir
from app.sftp_client import test_sftp_server_connection
from app.storage import ConfigStore
from app.weblogic_client import (
    inspect_weblogic_app,
    list_weblogic_targets,
    test_weblogic_server_connection,
)


async def _parse_json_body(request: Request) -> dict[str, Any]:
    """解析並驗證 Content-Type: application/json 請求主體。"""
    content_type = request.headers.get("content-type", "")
    if "application/json" not in content_type.lower():
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "寫入請求必須使用 Content-Type: application/json。",
            status_code=400,
        )
    try:
        body = await request.json()
    except Exception:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "請求內容不是有效的 JSON 格式。",
            status_code=400,
        ) from None

    if not isinstance(body, dict):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "JSON 請求主體必須為物件格式。",
            status_code=400,
        )
    return body


def create_app(
    base_dir: Optional[Path] = None,
    config_store: Optional[ConfigStore] = None,
    job_manager: Optional[JobManager] = None,
    connection_tester: Optional[Callable[..., dict[str, str]]] = None,
    weblogic_tester: Optional[Callable[..., dict[str, Any]]] = None,
    weblogic_targets_lister: Optional[Callable[..., dict[str, Any]]] = None,
    weblogic_inspector: Optional[Callable[..., dict[str, Any]]] = None,
    shutdown_callback: Optional[Callable[[], None]] = None,
) -> FastAPI:
    """建立並初始化 FastAPI 應用程式實例。"""
    resolved_base_dir = base_dir or get_base_dir()
    store = config_store or ConfigStore(resolved_base_dir)
    if config_store is None:
        store.initialize_and_load()

    jobs = job_manager or JobManager(store)
    if job_manager is None:
        jobs.recover_interrupted_jobs_on_startup()

    tester = connection_tester or test_sftp_server_connection
    wl_tester = weblogic_tester or test_weblogic_server_connection
    wl_targets_lister = weblogic_targets_lister or list_weblogic_targets
    wl_inspector = weblogic_inspector or inspect_weblogic_app

    app = FastAPI(
        title="Windows 本機 SFTP 檔案上傳工具",
        version="1.3.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    app.state.config_store = store
    app.state.job_manager = jobs

    @app.middleware("http")
    async def disable_static_browser_cache(request: Request, call_next: Callable[..., Any]) -> Response:
        response = await call_next(request)
        path = request.url.path
        if path == "/" or path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    # -------------------- 統一例外處理 --------------------

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        err = AppError(
            ErrorCode.CONFIG_INVALID,
            f"請求參數驗證失敗：{exc}",
            status_code=400,
        )
        return JSONResponse(status_code=400, content=err.to_dict())

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, _exc: Exception) -> JSONResponse:
        err = AppError(
            ErrorCode.INTERNAL_ERROR,
            "伺服器發生未預期的內部錯誤。",
            status_code=500,
        )
        return JSONResponse(status_code=500, content=err.to_dict())

    # -------------------- 系統與設定 API --------------------

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        cfg = store.get_settings()
        cfg["activeJobId"] = jobs.get_active_job_id()
        return cfg

    @app.post("/api/shutdown")
    async def shutdown_app() -> dict[str, Any]:
        """安全退出：若有工作執行中，回傳 409 DEPLOYMENT_ALREADY_RUNNING。"""
        active_id = jobs.get_active_job_id()
        if active_id is not None:
            raise AppError(
                ErrorCode.DEPLOYMENT_ALREADY_RUNNING,
                "目前仍有佈署工作正在執行中，請等待工作完成後再退出工具。",
                status_code=409,
                details={"jobId": active_id},
            )

        if shutdown_callback is not None:
            threading.Timer(0.2, shutdown_callback).start()
        else:
            def _stop_process() -> None:
                os.kill(os.getpid(), signal.SIGINT)

            threading.Timer(0.3, _stop_process).start()

        return {"status": "SHUTTING_DOWN", "message": "本機服務即將關閉。"}

    # -------------------- 設定檔匯出與匯入 API --------------------

    @app.get("/api/config/export")
    async def export_config() -> dict[str, Any]:
        return store.export_config()

    @app.post("/api/config/import")
    async def import_config(request: Request) -> dict[str, Any]:
        active_id = jobs.get_active_job_id()
        if active_id is not None:
            raise AppError(
                ErrorCode.DEPLOYMENT_ALREADY_RUNNING,
                "目前仍有佈署工作正在執行中，請等待工作完成後再匯入設定。",
                status_code=409,
                details={"jobId": active_id},
            )
        payload = await _parse_json_body(request)
        return store.import_config(payload)

    # -------------------- Server 管理 API --------------------

    @app.get("/api/servers")
    async def list_servers() -> dict[str, Any]:
        return {"servers": store.list_servers_public()}

    @app.post("/api/servers", status_code=201)
    async def create_server(request: Request) -> dict[str, Any]:
        payload = await _parse_json_body(request)
        return store.create_server(payload)

    @app.put("/api/servers/reorder")
    async def reorder_servers(request: Request) -> dict[str, Any]:
        payload = await _parse_json_body(request)
        reordered = store.reorder_servers(payload.get("serverIds"))
        return {"servers": reordered}

    @app.put("/api/servers/{server_id}")
    async def update_server(server_id: str, request: Request) -> dict[str, Any]:
        payload = await _parse_json_body(request)
        return store.update_server(server_id, payload)

    @app.delete("/api/servers/{server_id}", status_code=204)
    async def delete_server(server_id: str) -> Response:
        store.delete_server(server_id)
        return Response(status_code=204)

    @app.post("/api/servers/{server_id}/test-connection")
    async def test_server_connection(server_id: str) -> dict[str, Any]:
        srv = store.get_server_with_credentials(server_id)
        jh = srv.get("jumpHost") or {}
        jump_hops = srv.get("jumpChain") if jh.get("enabled") else None
        kwargs: dict[str, Any] = {
            "host": srv["host"],
            "port": srv["port"],
            "username": srv["username"],
            "password": srv["password"],
        }
        if jump_hops:
            kwargs["jump_hops"] = jump_hops
        res = tester(**kwargs)
        return res

    @app.post("/api/servers/{server_id}/test-weblogic")
    async def test_server_weblogic(server_id: str) -> dict[str, Any]:
        srv = store.get_server_with_credentials(server_id)
        wl = srv.get("weblogic") or {}
        jh = srv.get("jumpHost") or {}
        jump_hops = srv.get("jumpChain") if (jh.get("enabled") and jh.get("tunnelWeblogic")) else None
        kwargs: dict[str, Any] = {
            "admin_url": wl.get("adminUrl", ""),
            "username": wl.get("username", ""),
            "password": wl.get("password", ""),
            "rest_version": wl.get("restVersion", DEFAULT_WEBLOGIC_REST_VERSION),
        }
        if jump_hops:
            kwargs["jump_hops"] = jump_hops
        res = wl_tester(**kwargs)
        return res

    @app.get("/api/servers/{server_id}/weblogic/targets")
    async def get_server_weblogic_targets(server_id: str) -> dict[str, Any]:
        srv = store.get_server_with_credentials(server_id)
        wl = srv.get("weblogic") or {}
        jh = srv.get("jumpHost") or {}
        jump_hops = srv.get("jumpChain") if (jh.get("enabled") and jh.get("tunnelWeblogic")) else None
        kwargs: dict[str, Any] = {
            "admin_url": wl.get("adminUrl", ""),
            "username": wl.get("username", ""),
            "password": wl.get("password", ""),
            "rest_version": wl.get("restVersion", DEFAULT_WEBLOGIC_REST_VERSION),
        }
        if jump_hops:
            kwargs["jump_hops"] = jump_hops
        return wl_targets_lister(**kwargs)

    # -------------------- 佈署設定 (Profiles) API --------------------

    @app.get("/api/profiles")
    async def list_profiles() -> dict[str, Any]:
        return {"deploymentProfiles": store.list_profiles()}

    @app.put("/api/profiles/reorder")
    async def reorder_profiles(request: Request) -> dict[str, Any]:
        payload = await _parse_json_body(request)
        reordered = store.reorder_profiles(payload.get("profileIds"))
        return {"deploymentProfiles": reordered}

    @app.get("/api/profiles/{profile_id}/weblogic-status")
    async def get_profile_weblogic_status(
        profile_id: str,
        apTargetId: Optional[str] = None,
    ) -> dict[str, Any]:
        profile = store.get_profile(profile_id)
        if profile.get("mode") != ProfileMode.WEBLOGIC:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                "僅 WebLogic 模式佈署設定支援 AP 存在性偵測。",
                status_code=400,
            )

        wl_block = profile.get("weblogic") or {}
        ap_targets = wl_block.get("apTargets") or []
        if not ap_targets:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                "此佈署設定尚未配置 AP 目標清單。",
                status_code=400,
            )

        if apTargetId is not None and apTargetId.strip():
            selected_ap = next(
                (ap for ap in ap_targets if ap["id"] == apTargetId.strip()),
                None,
            )
            if selected_ap is None:
                raise AppError(
                    ErrorCode.CONFIG_INVALID,
                    f"找不到指定的目標 AP：{apTargetId}",
                    status_code=400,
                )
        elif len(ap_targets) == 1:
            selected_ap = ap_targets[0]
        else:
            selected_ap = ap_targets[0]

        if not wl_block.get("redeployEnabled", False):
            return {
                "redeployEnabled": False,
                "apTargetId": selected_ap["id"],
                "apCode": selected_ap["apCode"],
                "appName": selected_ap.get("appName", ""),
                "configuredTargets": selected_ap.get("targets", ""),
                "exists": None,
                "state": None,
                "currentTargets": [],
                "recommendedAction": "upload_only",
                "availableTargets": [],
            }

        srv = store.get_server_with_credentials(profile["serverId"])
        wl = srv.get("weblogic") or {}
        jh = srv.get("jumpHost") or {}
        jump_hops = srv.get("jumpChain") if (jh.get("enabled") and jh.get("tunnelWeblogic")) else None

        insp_kwargs: dict[str, Any] = {
            "admin_url": wl.get("adminUrl", ""),
            "username": wl.get("username", ""),
            "password": wl.get("password", ""),
            "rest_version": wl.get("restVersion", DEFAULT_WEBLOGIC_REST_VERSION),
            "app_name": selected_ap.get("appName", ""),
        }
        if jump_hops:
            insp_kwargs["jump_hops"] = jump_hops
        insp_res = wl_inspector(**insp_kwargs)

        available_targets: list[dict[str, str]] = []
        try:
            tgt_kwargs: dict[str, Any] = {
                "admin_url": wl.get("adminUrl", ""),
                "username": wl.get("username", ""),
                "password": wl.get("password", ""),
                "rest_version": wl.get("restVersion", DEFAULT_WEBLOGIC_REST_VERSION),
            }
            if jump_hops:
                tgt_kwargs["jump_hops"] = jump_hops
            t_res = wl_targets_lister(**tgt_kwargs)
            available_targets = list(t_res.get("targets") or [])
        except Exception:
            available_targets = []

        return {
            "redeployEnabled": True,
            "apTargetId": selected_ap["id"],
            "apCode": selected_ap["apCode"],
            "appName": selected_ap.get("appName", ""),
            "configuredTargets": selected_ap.get("targets", ""),
            "exists": insp_res.get("exists"),
            "state": insp_res.get("state"),
            "currentTargets": insp_res.get("currentTargets", []),
            "recommendedAction": insp_res.get("recommendedAction", WeblogicDeployAction.REDEPLOY),
            "availableTargets": available_targets,
        }

    @app.get("/api/profiles/{profile_id}")
    async def get_profile(profile_id: str) -> dict[str, Any]:
        return store.get_profile(profile_id)

    @app.post("/api/profiles", status_code=201)
    async def create_profile(request: Request) -> dict[str, Any]:
        payload = await _parse_json_body(request)
        return store.create_profile(payload)

    @app.put("/api/profiles/{profile_id}")
    async def update_profile(profile_id: str, request: Request) -> dict[str, Any]:
        payload = await _parse_json_body(request)
        return store.update_profile(profile_id, payload)

    @app.delete("/api/profiles/{profile_id}", status_code=204)
    async def delete_profile(profile_id: str) -> Response:
        store.delete_profile(profile_id)
        return Response(status_code=204)

    # -------------------- 佈署工作與歷史紀錄 API --------------------

    @app.post("/api/deployments", status_code=202)
    async def create_deployment(request: Request) -> dict[str, Any]:
        payload = await _parse_json_body(request)
        profile_id = payload.get("profileId")
        ap_target_id = payload.get("apTargetId")
        deploy_action = payload.get("deployAction", WeblogicDeployAction.REDEPLOY)
        targets_override = payload.get("targetsOverride")
        save_target_to_profile = payload.get("saveTargetToProfile", False)
        return jobs.start_deployment(
            profile_id,
            ap_target_id=ap_target_id,
            deploy_action=deploy_action,
            targets_override=targets_override,
            save_target_to_profile=save_target_to_profile,
        )

    @app.get("/api/deployments/active")
    async def get_active_deployment() -> dict[str, Any]:
        return {"activeJob": jobs.get_active_job_snapshot()}

    @app.get("/api/deployments")
    async def list_deployments(request: Request) -> dict[str, Any]:
        raw_page = request.query_params.get("page", "1")
        raw_page_size = request.query_params.get("pageSize", "20")
        try:
            page = int(raw_page)
            page_size = int(raw_page_size)
        except ValueError:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                "分頁參數 page 與 pageSize 必須為有效整數。",
                status_code=400,
            ) from None
        return jobs.list_jobs_paginated(page=page, page_size=page_size)

    @app.get("/api/deployments/{job_id}")
    async def get_deployment(job_id: str) -> dict[str, Any]:
        return jobs.get_job(job_id)

    # -------------------- 內嵌前端靜態資源服務 --------------------

    static_dir = get_static_dir()
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/")
        async def serve_index() -> FileResponse:
            return FileResponse(static_dir / "index.html")

    return app
