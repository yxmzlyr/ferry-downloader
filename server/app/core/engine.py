"""调度引擎：任务并发控制、进度采样、状态广播、订阅轮询、持久化。"""
from __future__ import annotations

import asyncio
import math
import time
from collections import OrderedDict, deque
from functools import partial
from pathlib import Path
from typing import Any, Callable

import httpx

from ..config import DATA_DIR
from ..store.repo import SettingsRepo, SubscriptionRepo, TaskRepo
from .base_task import ACTIVE_STATES, BaseTask
from .browser_task import BrowserTask
from .creator import build_record
from .feed import fetch_feed, match_keywords
from .fsutil import remove_dir
from .hls_task import HlsTask
from .http_task import HttpTask
from .net import normalize_proxy
from .probe import build_headers, is_direct_cn_host
from .throttle import RateLimiter
from . import updater
from .torrent import TorrentEngine
from .torrent_task import TorrentTask
from .url_policy import validate_public_http_url
from .video_task import VideoTask

MAX_TASKS_IN_SNAPSHOT = 512  # 单帧最多推送的任务数，避免前端被超大列表拖慢
MAX_ITEMS_PER_CHECK = 5
MAX_SEEN_ITEMS = 2000  # 每个订阅保留的已见条目上限
CLIENT_CONFIG_ERRORS = (ValueError, httpx.InvalidURL, ImportError, OSError)


class _UnavailableTransport(httpx.AsyncBaseTransport):
    """配置异常时允许进入设置页，禁止共享连接池静默改走直连。"""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raise httpx.ProxyError("网络配置不可用，请检查代理和系统证书路径后重新保存代理设置", request=request)


class Engine:
    def __init__(
        self, repo: TaskRepo, settings_repo: SettingsRepo, sub_repo: SubscriptionRepo
    ) -> None:
        self._repo = repo
        self._settings_repo = settings_repo
        self._subs = sub_repo
        self._tasks: dict[str, BaseTask] = {}
        # 任务 ID 同时用于去重与 FIFO 排序。暂停时直接撤销队位，恢复时排到队尾。
        self._queue: OrderedDict[str, None] = OrderedDict()
        self._schedule_changed = asyncio.Event()
        self._subscribers: set[asyncio.Queue] = set()
        self._global = RateLimiter(int(settings_repo.get("global_speed_limit") or 0))
        self._torrent = TorrentEngine()
        self._client: httpx.AsyncClient | None = None
        self._direct_client: httpx.AsyncClient | None = None
        self._current_proxy: str | None = None
        self._http_ready = False
        self._closing_clients: set[asyncio.Task] = set()
        self._scheduler: asyncio.Task | None = None
        self._ticker: asyncio.Task | None = None
        self._feeds: asyncio.Task | None = None
        self._checks: dict[str, asyncio.Task[int]] = {}
        self._update: asyncio.Task | None = None
        self._running: set[asyncio.Task] = set()
        self._stopping = False
        self._progress_saved: dict[str, tuple[int, float]] = {}
        self._recent_errors: deque[dict[str, Any]] = deque(maxlen=32)
        self._task_builders = {
            "torrent": lambda record, common: TorrentTask(record, torrent_engine=self._torrent, **common),
            "hls": lambda record, common: HlsTask(record, **common),
            "video": lambda record, common: VideoTask(record, **common),
            "browser": lambda record, common: BrowserTask(record, **common),
            "http": lambda record, common: HttpTask(record, **common),
        }

    # ---------------------------------------------------------------- 启动/关闭
    def _new_client(self, proxy: str | None, *, trust_env: bool = True) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(connect=20.0, read=60.0, write=30.0, pool=20.0),
            limits=httpx.Limits(max_connections=256, max_keepalive_connections=64),
            proxy=proxy,
            trust_env=trust_env,
        )

    def client_for(self, url: str) -> httpx.AsyncClient | None:
        if self._direct_client is not None and is_direct_cn_host(url):
            return self._direct_client
        return self._client

    async def start(self) -> None:
        self._stopping = False
        proxy = str(self._settings_repo.get("proxy") or "").strip() or None
        self._current_proxy = proxy
        try:
            if "proxy" in self._settings_repo.invalid_keys:
                raise ValueError("代理配置损坏")
            self._client = self._new_client(normalize_proxy(proxy) or None)
            self._http_ready = True
        except CLIENT_CONFIG_ERRORS as exc:
            self._record_error("http-client-init", exc)
            self._http_ready = False
            self._client = httpx.AsyncClient(transport=_UnavailableTransport(), trust_env=False)
        self._direct_client = self._new_client(None, trust_env=False)
        self._repo.reset_stale()
        for record in self._repo.list():
            try:
                task = self._build(record)
                if not math.isfinite(task.created_at):
                    raise ValueError("任务时间无效")
            except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
                self._record_error("task-restore", exc)
                continue
            self._tasks[task.id] = task
        self._scheduler = asyncio.create_task(self._schedule_loop(), name="scheduler")
        self._ticker = asyncio.create_task(self._tick_loop(), name="ticker")
        self._feeds = asyncio.create_task(self._feed_loop(), name="feeds")
        self._update = asyncio.create_task(self._auto_update(), name="auto-update")

    async def stop(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        handles = [h for h in (self._scheduler, self._ticker, self._feeds, self._update) if h]
        handles.extend(self._checks.values())
        for handle in handles:
            handle.cancel()
        if handles:
            await asyncio.gather(*handles, return_exceptions=True)
        self._queue.clear()
        for task in list(self._tasks.values()):
            if task.active or task.status == "queued":
                try:
                    await asyncio.wait_for(task.shutdown(), timeout=8)
                except asyncio.TimeoutError:
                    if task._runner and not task._runner.done():
                        task._runner.cancel()
                    task.stop.set()
                    task.status = "paused"
                    try:
                        task._persist(status="paused", downloaded=task.downloaded)
                    except Exception as exc:
                        self._record_error("shutdown-persist", exc)
                except Exception as exc:
                    self._record_error("shutdown-task", exc)
        runners = list(self._running)
        if runners:
            done, pending = await asyncio.wait(runners, timeout=5)
            for runner in pending:
                runner.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        self._torrent.shutdown()
        if self._closing_clients:
            await asyncio.gather(*self._closing_clients, return_exceptions=True)
        if self._client:
            await self._client.aclose()
        if self._direct_client:
            await self._direct_client.aclose()

    def _build(self, record: dict[str, Any]) -> BaseTask:
        common = {
            "repo": self._repo,
            "client": self.client_for(record["url"]),
            "settings": self._settings_repo.all(),
            "global_limiter": self._global,
        }
        kind = record.get("kind") or "http"
        builder = self._task_builders.get(kind, self._task_builders["http"])
        return builder(record, common)  # type: ignore[return-value]

    def register_task_builder(
        self, kind: str, builder: Callable[[dict[str, Any], dict[str, Any]], BaseTask]
    ) -> None:
        """Register a task implementation while preserving FIFO scheduling."""
        normalized = kind.strip().lower()
        if not normalized or normalized in self._task_builders:
            raise ValueError("任务类型为空或已注册")
        self._task_builders[normalized] = builder

    # ---------------------------------------------------------------- 基础访问
    @property
    def repo(self) -> TaskRepo:
        return self._repo

    @property
    def settings_repo(self) -> SettingsRepo:
        return self._settings_repo

    @property
    def sub_repo(self) -> SubscriptionRepo:
        return self._subs

    @property
    def client(self) -> httpx.AsyncClient:
        assert self._client is not None
        return self._client

    def settings(self) -> dict[str, Any]:
        return self._settings_repo.all()

    def diagnostics(self) -> dict[str, Any]:
        loops = {
            name: bool(handle and not handle.done())
            for name, handle in (("scheduler", self._scheduler), ("ticker", self._ticker),
                                 ("feeds", self._feeds), ("update", self._update))
        }
        return {
            "stopping": self._stopping,
            "queue_size": len(self._queue),
            "queued_ids": len(self._queue),
            "running_slots": len(self._running),
            "max_concurrent_tasks": int(self._settings_repo.get("max_concurrent_tasks") or 1),
            "background_loops": loops,
            "invalid_settings": sorted(self._settings_repo.invalid_keys),
            "http_client_ready": self._http_ready,
            "recent_errors": list(self._recent_errors),
        }

    def _record_error(self, component: str, error: BaseException) -> None:
        self._recent_errors.append({"time": time.time(), "component": component,
                                    "type": type(error).__name__})

    # ---------------------------------------------------------------- 任务操作
    def create(self, record: dict[str, Any], autostart: bool = True) -> BaseTask:
        if self._stopping:
            raise RuntimeError("下载引擎正在关闭")
        task = self._build(record)
        self._tasks[task.id] = task
        if autostart and self._settings_repo.get("auto_start"):
            self.enqueue(task.id)
        elif task.status == "queued":
            task.status = "paused"
            self._repo.update(task.id, status="paused")
        return task

    def get(self, task_id: str) -> BaseTask | None:
        return self._tasks.get(task_id)

    def enqueue(self, task_id: str) -> None:
        if self._stopping:
            return
        if task_id in self._queue:
            return
        task = self._tasks.get(task_id)
        if not task or task.status in ACTIVE_STATES or task.status == "done":
            return
        task.status = "queued"
        self._queue[task_id] = None
        self._schedule_changed.set()

    async def pause(self, task_id: str) -> None:
        task = self._tasks.get(task_id)
        if not task:
            return
        self._queue.pop(task_id, None)
        await task.pause()

    async def resume(self, task_id: str) -> None:
        task = self._tasks.get(task_id)
        if self._stopping or not task or task.status not in ("paused", "cancelled", "error"):
            return
        task.error = None
        task.resume()
        self.enqueue(task_id)

    async def cancel(self, task_id: str) -> None:
        task = self._tasks.get(task_id)
        if not task:
            return
        self._queue.pop(task_id, None)
        await task.cancel()

    def remove(self, task_id: str, delete_files: bool = False) -> None:
        task = self._tasks.pop(task_id, None)
        self._queue.pop(task_id, None)
        self._progress_saved.pop(task_id, None)
        if task:
            task.dispose(delete_files)
            remove_dir(task.workspace)
            if delete_files and task.kind != "torrent" and task.status == "done" and task.final_path:
                candidate = task.final_path
                try:
                    root = task.directory.resolve(strict=True)
                    resolved = candidate.resolve(strict=True)
                    if resolved.is_file() and resolved.parent == root and candidate.parent.resolve() == root:
                        candidate.unlink()
                except (OSError, RuntimeError):
                    pass
        self._repo.delete(task_id)

    async def pause_all(self) -> int:
        # 先撤掉等待中的队位，防止活动任务收尾时调度器又启动下一个任务。
        targets = list(self._queue) + [task.id for task in self._tasks.values() if task.active]
        for task_id in targets:
            await self.pause(task_id)
        if targets:
            self._broadcast(self.snapshot())
        return len(targets)

    async def resume_all(self) -> int:
        targets = [
            task.id for task in list(self._tasks.values())
            if task.status in ("paused", "cancelled")
        ]
        for task_id in targets:
            await self.resume(task_id)
        if targets:
            self._broadcast(self.snapshot())
        return len(targets)

    async def retry_failed(self) -> int:
        targets = [
            task.id for task in list(self._tasks.values())
            if task.status == "error"
        ]
        for task_id in targets:
            await self.resume(task_id)
        if targets:
            self._broadcast(self.snapshot())
        return len(targets)

    def clear_done(self, delete_files: bool = False) -> int:
        targets = [
            task.id for task in list(self._tasks.values())
            if task.status == "done"
        ]
        for task_id in targets:
            self.remove(task_id, delete_files=delete_files)
        if targets:
            self._broadcast(self.snapshot())
        return len(targets)

    def apply_settings(self) -> dict[str, Any]:
        settings = self._settings_repo.all()
        self._global.set_rate(int(settings["global_speed_limit"]))
        self._torrent.apply_limits(settings)
        for task in self._tasks.values():
            task.apply_settings(settings)
        self._schedule_changed.set()
        return settings

    async def reload_client_if_needed(self) -> bool:
        """代理设置变更时热重建共享 HTTP 客户端，无需重启应用。"""
        previous = self._client
        if "proxy" in self._settings_repo.invalid_keys:
            return False
        await self.update_settings({"proxy": self._settings_repo.get("proxy")})
        return self._client is not previous

    async def update_settings(self, changes: dict[str, Any]) -> dict[str, Any]:
        """先构建候选连接池，整批设置落库成功后再切换运行配置。"""
        new_proxy = self._current_proxy
        if "proxy" in changes:
            new_proxy = normalize_proxy(changes["proxy"]) or None
            changes = {**changes, "proxy": new_proxy or ""}
        candidate = None
        if self._client is not None and "proxy" in changes and (
            new_proxy != self._current_proxy or not self._http_ready
        ):
            try:
                candidate = self._new_client(new_proxy)
            except CLIENT_CONFIG_ERRORS as exc:
                raise ValueError("网络配置无效，请检查代理地址、代理组件和系统证书路径") from exc
        try:
            self._settings_repo.patch(changes)
        except Exception:
            if candidate is not None:
                await candidate.aclose()
            raise
        if candidate is not None:
            self._replace_client(candidate, new_proxy)
        return self.apply_settings()

    def _replace_client(self, new_client: httpx.AsyncClient, new_proxy: str | None) -> None:
        old_client = self._client
        assert old_client is not None
        # 已经拿到旧连接池的分片和 RSS 请求，可能比固定的延时长得多。
        users = set(self._checks.values())
        for task in self._tasks.values():
            if task._client is old_client and task._runner and not task._runner.done():
                users.add(task._runner)
        self._client = new_client
        self._http_ready = True
        self._current_proxy = new_proxy
        for task in self._tasks.values():
            task._client = self.client_for(task.url)  # noqa: SLF001

        async def _close_later(client: httpx.AsyncClient) -> None:
            if users:
                await asyncio.wait(users)
            try:
                await client.aclose()
            except Exception as exc:
                self._record_error("old-http-client", exc)

        closing = asyncio.create_task(_close_later(old_client), name="close-old-http-client")
        self._closing_clients.add(closing)
        closing.add_done_callback(self._closing_clients.discard)

    # ---------------------------------------------------------------- 调度
    async def _schedule_loop(self) -> None:
        while not self._stopping:
            await self._schedule_changed.wait()
            self._schedule_changed.clear()
            limit = max(1, int(self._settings_repo.get("max_concurrent_tasks") or 1))
            while self._queue and len(self._running) < limit and not self._stopping:
                task_id, _ = self._queue.popitem(last=False)
                task = self._tasks.get(task_id)
                if not task or task.status != "queued":
                    continue
                try:
                    runner = task.start()
                except Exception as exc:
                    self._task_failure(task, "task-start", exc)
                    continue
                self._running.add(runner)
                runner.add_done_callback(partial(self._slot_finished, task))

    def _slot_finished(self, task: BaseTask, runner: asyncio.Task) -> None:
        self._running.discard(runner)
        self._schedule_changed.set()
        if runner.cancelled():
            if self._stopping or self._tasks.get(task.id) is not task or task._runner is not runner:
                return
            if task.active or task.status == "paused":
                task.status = "paused"
                task.speed = 0
                try:
                    task._persist(status="paused", downloaded=task.downloaded)
                except Exception as exc:
                    self._record_error("task-pause-save", exc)
        elif (error := runner.exception()) is not None and task._runner is runner:
            self._task_failure(task, "task-runner", error)

    def _task_failure(self, task: BaseTask, component: str, error: BaseException) -> None:
        self._record_error(component, error)
        # 下载实现已处理的结束状态、被移除的任务和关闭过程都不能被迟到的回调改写。
        if self._stopping or self._tasks.get(task.id) is not task:
            return
        if not task.active and task.status != "queued":
            return
        task.status = "error"
        task.speed = 0
        task.error = f"任务意外中断（{type(error).__name__}），可重试"
        try:
            task._persist(status="error", error=task.error, downloaded=task.downloaded)
        except Exception as exc:
            self._record_error("task-failure-save", exc)

    # ---------------------------------------------------------------- 订阅
    async def _feed_loop(self) -> None:
        while True:
            try:
                await self.poll_subscriptions()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._record_error("rss-poll", exc)
            await asyncio.sleep(60)

    async def poll_subscriptions(self) -> None:
        now = time.time()
        for sub in self._subs.list():
            if not sub["enabled"]:
                continue
            last = sub["last_check"] or 0
            if now - last < int(sub["interval_min"]) * 60:
                continue
            try:
                await self.check_subscription(sub, automatic=True)
            except Exception as exc:
                self._record_error("rss-check", exc)

    async def check_subscription(self, sub: dict[str, Any], *, automatic: bool = False) -> int:
        """手动检查与后台轮询共享同一次抓取，调用方断开时不打断其他等待者。"""
        sub_id = sub["id"]
        if self._stopping:
            return 0
        check = self._checks.get(sub_id)
        if check is None:
            current = self._subs.get(sub_id)
            if not current:
                return 0
            if automatic and (not current["enabled"] or current["last_check"] != sub["last_check"]):
                return 0
            check = asyncio.create_task(self._check_subscription(current), name=f"rss-{sub_id}")
            self._checks[sub_id] = check

            def finished(handle: asyncio.Task) -> None:
                self._checks.pop(sub_id, None)
                if not handle.cancelled():
                    handle.exception()  # 即使所有等待者均已断开，也要接收异常。

            check.add_done_callback(finished)
        return await asyncio.shield(check)

    async def _check_subscription(self, sub: dict[str, Any]) -> int:
        sub_id = sub["id"]
        baseline = sub["last_check"] is None
        settings = self.settings()
        items = await fetch_feed(self.client, sub["url"], build_headers(str(settings["user_agent"])))
        if self._stopping or self._subs.get(sub_id) != sub:
            return 0
        seen = list(sub["seen"])
        visited = set(seen)
        directory = Path(sub["directory"]).expanduser()
        directory.mkdir(parents=True, exist_ok=True)

        created = 0
        # 只处理去重窗口覆盖的条目，防止超长订阅的历史条目反复被当成新增。
        for item in reversed(items[:MAX_SEEN_ITEMS]):
            if item.uid in visited:
                continue
            visited.add(item.uid)
            if baseline or not item.target or not match_keywords(item.title, sub["keywords"]):
                seen.append(item.uid)
                continue
            if created >= MAX_ITEMS_PER_CHECK:
                break
            try:
                target = await validate_public_http_url(item.target)
                data = await build_record(
                    client=self.client,
                    url=target,
                    mirrors=[],
                    directory=directory,
                    filename=None,
                    connections=int(settings["connections"]),
                    headers={},
                    checksum_type=settings["checksum_type"],
                    checksum=None,
                    start=True,
                )
            except Exception as exc:
                self._record_error("rss-item", exc)
                if self._stopping or self._subs.get(sub_id) != sub:
                    return created
                continue
            if self._stopping:
                return created
            seen.append(item.uid)
            result = self._subs.add_item(sub, data, seen[-MAX_SEEN_ITEMS:])
            if result is None:
                return created
            record, sub = result
            self.create(record, autostart=True)
            created += 1

        if self._subs.get(sub_id) == sub:
            self._subs.update(sub_id, seen=seen[-MAX_SEEN_ITEMS:], last_check=time.time())
        return created

    def resolve_update_source(self) -> str:
        """设置里的更新源优先；为空时寻找投放的 update-source.json。"""
        source = (self._settings_repo.get("update_source") or "").strip()
        if source:
            return source
        import sys

        candidates = [DATA_DIR / "update-source.json"]
        if getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable).parent / "update-source.json")
        for candidate in candidates:
            try:
                if candidate.is_file():
                    return str(candidate)
            except OSError:
                continue
        return ""

    async def _auto_update(self) -> None:
        # 启动后 4 秒执行首次自动检查，之后每 4 小时静默复查一次
        delay = 4
        while True:
            await asyncio.sleep(delay)
            delay = 4 * 3600
            source = self.resolve_update_source()
            if not source:
                continue
            if updater.status().get("stage") in ("downloading", "ready", "applying"):
                continue
            try:
                await updater.check(source, self._client)
                self._broadcast(self.snapshot())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._record_error("auto-update", exc)

    # ---------------------------------------------------------------- 采样与广播
    async def _tick_loop(self) -> None:
        last = time.monotonic()
        counter = 0
        while True:
            await asyncio.sleep(0.5)
            now = time.monotonic()
            dt = max(now - last, 1e-3)
            last = now
            for task in self._tasks.values():
                try:
                    task.sample_speed(dt)
                except Exception as exc:
                    task.speed = 0
                    self._record_error("task-sample", exc)
            if self._subscribers:
                self._broadcast(self.snapshot())
            counter += 1
            if counter % 8 == 0:
                self._persist_progress()

    def _persist_progress(self) -> None:
        now = time.monotonic()
        for task in self._tasks.values():
            if task.active:
                previous, saved_at = self._progress_saved.get(task.id, (-1, 0.0))
                if task.downloaded != previous and (task.downloaded - previous >= 1024 * 1024 or now - saved_at >= 4):
                    try:
                        self._repo.update(task.id, downloaded=task.downloaded)
                    except Exception as exc:
                        self._record_error("progress-save", exc)
                        continue
                    self._progress_saved[task.id] = (task.downloaded, now)

    def snapshot(self) -> dict[str, Any]:
        tasks = sorted(self._tasks.values(), key=lambda item: item.created_at, reverse=True)
        payload = []
        for task in tasks[:MAX_TASKS_IN_SNAPSHOT]:
            try:
                payload.append(task.snapshot())
            except Exception as exc:
                self._record_error("task-snapshot", exc)
                payload.append(BaseTask.snapshot(task, details=False))
        speed = sum(task.speed for task in tasks if task.status == "downloading")
        return {
            "tasks": payload,
            "stats": {
                "speed": speed,
                "active": sum(1 for task in tasks if task.status == "downloading"),
                "queued": sum(1 for task in tasks if task.status == "queued"),
                "done": sum(1 for task in tasks if task.status == "done"),
                "paused": sum(1 for task in tasks if task.status in ("paused", "cancelled")),
                "error": sum(1 for task in tasks if task.status == "error"),
                "total": len(tasks),
            },
            "settings": self._settings_repo.all(),
            "update": updater.status(),
            "ts": time.time(),
        }

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=4)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def _broadcast(self, payload: dict[str, Any]) -> None:
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                pass
