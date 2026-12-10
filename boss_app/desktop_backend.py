"""Run the existing application in the desktop process, without a web server."""

import asyncio
import concurrent.futures
import queue
import threading

import httpx


class DesktopBackend:
    def __init__(self):
        self.events = queue.SimpleQueue()
        self.loop = None
        self.shutdown = None
        self.client = None
        self.stop_requested = threading.Event()
        self.thread = threading.Thread(target=self._run, name="desktop-backend", daemon=True)

    def start(self):
        self.thread.start()

    def _run(self):
        try:
            # main configures Windows' subprocess-capable asyncio policy.
            from boss_app.main import API_TOKEN, app

            asyncio.run(self._serve(app, API_TOKEN))
        except Exception as exc:
            self.events.put(("startup-error", exc))

    async def _serve(self, app, token):
        self.loop = asyncio.get_running_loop()
        self.shutdown = asyncio.Event()
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://desktop.internal",
                headers={"Authorization": f"Bearer {token}"},
            ) as client:
                self.client = client
                self.events.put(("ready", None))
                if not self.stop_requested.is_set():
                    await self.shutdown.wait()
                # Finish cancellation before the application closes its browser.
                tasks = asyncio.all_tasks() - {asyncio.current_task()}
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    def submit(self, key, method, path, *, callback=None, **kwargs):
        future = asyncio.run_coroutine_threadsafe(self._request(method, path, kwargs), self.loop)

        def completed(result):
            try:
                payload = result.result()
            except concurrent.futures.CancelledError:
                return
            except Exception as exc:
                self.events.put(("request-error", (key, exc)))
            else:
                self.events.put(("result", (key, callback, payload)))

        future.add_done_callback(completed)

    async def _request(self, method, path, kwargs):
        upload = kwargs.pop("upload", None)
        if upload:
            with upload.open("rb") as handle:
                response = await self.client.request(method, path, files={"file": (upload.name, handle)}, **kwargs)
        else:
            response = await self.client.request(method, path, **kwargs)
        if response.is_success and response.headers.get("content-type", "").startswith("image/png"):
            return {"image": response.content}
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(f"程序内部请求失败（{response.status_code}）") from exc
        if response.is_error or payload.get("status") == "error" or payload.get("success") is False:
            detail = payload.get("detail") or payload.get("message") or payload.get("error")
            if isinstance(detail, list):
                detail = "\n".join(f"{item['loc'][-1]}：{item['msg']}" for item in detail)
            raise RuntimeError(detail or f"操作失败（{response.status_code}）")
        return payload

    def stop(self):
        self.stop_requested.set()
        if self.shutdown is not None and not self.loop.is_closed():
            try:
                self.loop.call_soon_threadsafe(self.shutdown.set)
            except RuntimeError:
                pass  # The worker finished between the check and scheduling.
