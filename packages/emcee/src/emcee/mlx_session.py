"""Keeping only the model in use resident on the mlx-audio server.

Two TTS/STT models resident at once can crash the 16 GB station Mac. Spec
section 5 ("Unloading") of docs/superpowers/specs/2026-12-11-higgs-live-design.md:
before use (after the server lock is taken, and again before a switch to a
different TTS model) every loaded model except the one about to be used and the
STT model is DELETEd; after use every model the command used is DELETEd, best
effort. Ids are the server ids (a path for Higgs), not stable names.

`MlxSession` is the per-command object: it owns the server lock, the
before-use clearing and the after-use unload. Tests patch `make_unloader`.
"""
from collections.abc import Callable, Collection

import httpx
import typer

from emcee.config import EmceeConfig
from emcee.errors import EmceeError
from emcee.mlx_lock import ServerLock
from emcee.tts.resolve import TTSResolution

MODELS_PATH = "/v1/models"


class ServerUnreachable(Exception):
    """The mlx-audio server did not accept a connection."""


class UnloadError(Exception):
    """The server was reachable but a models request failed."""


class ServerPrepareError(EmceeError):
    def __init__(self, detail: str):
        super().__init__(f"could not free the mlx-audio server before use: {detail}")


class ModelUnloader:
    def __init__(self, url: str, *, timeout_s: float = 60.0,
                 transport: httpx.BaseTransport | None = None):
        self.url = url.rstrip("/")
        self._client = httpx.Client(timeout=timeout_s, transport=transport)

    def _request(self, method: str, **kwargs) -> httpx.Response:
        try:
            return self._client.request(method, self.url + MODELS_PATH, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ServerUnreachable(f"not reachable at {self.url}") from exc
        except httpx.HTTPError as exc:
            raise UnloadError(f"{type(exc).__name__}: {exc}") from exc

    def loaded(self) -> list[str]:
        resp = self._request("GET")
        if resp.status_code == 404:
            return []
        if resp.status_code != 200:
            raise UnloadError(f"GET {MODELS_PATH} returned HTTP {resp.status_code}")
        try:
            return [d["id"] for d in resp.json()["data"]]
        except (ValueError, KeyError, TypeError) as exc:
            raise UnloadError(f"GET {MODELS_PATH} returned an unreadable body") from exc

    def unload(self, server_id: str) -> None:
        resp = self._request("DELETE", params={"model_name": server_id})
        if resp.status_code not in (200, 204, 404):
            raise UnloadError(f"DELETE {server_id} returned HTTP {resp.status_code}")

    def clear_except(self, keep: Collection[str]) -> list[str]:
        removed = []
        for model_id in self.loaded():
            if model_id not in keep:
                self.unload(model_id)
                removed.append(model_id)
        return removed

    def close(self) -> None:
        self._client.close()


def make_unloader(url: str, timeout_s: float) -> ModelUnloader:
    """The seam tests patch: no offline test may reach a real server."""
    return ModelUnloader(url, timeout_s=timeout_s)


def _warn_stderr(message: str) -> None:
    typer.echo(message, err=True)


class MlxSession:
    def __init__(self, config: EmceeConfig, *, command: str,
                 unloader: ModelUnloader | None = None,
                 warn: Callable[[str], None] = _warn_stderr):
        self._config = config
        self._warn = warn
        self._lock = ServerLock(config.root, command=command)
        self._unloader = unloader
        self._prepared = False
        self._last_tts: str | None = None
        self.used: set[str] = set()

    def _get_unloader(self):
        if self._unloader is None:
            mlx = self._config.tts.mlx_audio
            self._unloader = make_unloader(mlx.url, 60.0)
        return self._unloader

    def acquire(self) -> None:
        if not self._lock.held:
            self._lock.acquire()

    def prepare(self, tts_id: str | None, stt_id: str | None) -> None:
        if tts_id is None and stt_id is None:
            return
        self.acquire()
        self.used.update(i for i in (tts_id, stt_id) if i is not None)
        if not self._prepared or tts_id != self._last_tts:
            keep = {i for i in (tts_id, stt_id) if i is not None}
            try:
                self._get_unloader().clear_except(keep)
            except ServerUnreachable:
                return  # preflight reports the down server
            except UnloadError as exc:
                raise ServerPrepareError(str(exc)) from exc
            self._prepared = True
            self._last_tts = tts_id

    def close(self) -> None:
        used, self.used = sorted(self.used), set()  # idempotent: a second close unloads nothing
        try:
            if self._config.tts.mlx_audio.unload_after and used:
                try:
                    unloader = self._get_unloader()
                except Exception as exc:
                    unloader = None
                    self._warn_unload(used, exc)
                if unloader is not None:
                    for model_id in used:
                        try:
                            unloader.unload(model_id)
                        except Exception as exc:
                            self._warn_unload([model_id], exc)
        finally:
            try:
                self._lock.release()
            except Exception:
                pass
            if self._unloader is not None:
                try:
                    self._unloader.close()
                except Exception:
                    pass

    def _warn_unload(self, ids: list[str], exc: Exception) -> None:
        for model_id in ids:
            try:
                self._warn(f"warning: could not unload {model_id} from mlx-audio ({exc})")
            except Exception:
                pass

    def __enter__(self) -> "MlxSession":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def server_ids(config: EmceeConfig, speech) -> tuple[str | None, str | None]:
    stt = config.tts.mlx_audio.stt_model if getattr(speech, "verifier", None) is not None else None
    return getattr(speech, "server_id", None), stt


def needs_server(config: EmceeConfig, resolution: TTSResolution) -> bool:
    return resolution.backend == "mlx_audio" or resolution.backend in config.tts.verify.backends
