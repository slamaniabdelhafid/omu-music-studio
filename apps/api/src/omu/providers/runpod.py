"""RunPod's API: one pod's status, start, stop and terminate (D-059, D-115); for a GPU session
(D-116) also GPU stock and price, creating a pod and listing pods.

REST API v2 (D-147), https://api.runpod.io/v2, from RunPod's v2 reference (docs.runpod.io/
api-reference-v2, read 2026-12-06):
- GET /v2/pods/{id}: the bare Pod (status PROVISIONING | STARTING | RUNNING | EXITED | ERROR |
  TERMINATED, the real state; cost in USD per hour; startedAt, createdAt ISO 8601; gpu {id, count};
  dataCenterId);
- GET /v2/pods: {"pods": [...], "pagination": {"nextCursor", "hasNextPage"}};
- POST /v2/pods: a nested body (gpu {id, count, allowedCudaVersions}, cloud, disk, ports, env, cmd);
  201 the Pod, 202 queued;
- POST /v2/pods/{id}/action {"action": "start" | "stop"}: 200 the Pod; 409 for an action the state
  doesn't allow;
- DELETE /v2/pods/{id}: 204;
- GET /v2/catalog/gpus?include=AVAILABILITY&product=POD: price and availability per GPU type;
- errors are RFC 9457 problem+json {title, status, detail}.

REST v1 (https://rest.runpod.io/v1) was retired on 2026-11-15 (RunPod's migration page); from the
server its host no longer resolves (owner, 2026-12-06). OMU stopped using GraphQL too: the catalog
replaces it. **Not verified against the real v2 API yet.**

The key is sent only in the Authorization header, never in a URL, never logged.

When a host can't be resolved or reached, a request is tried again briefly, then fails with a
message that names the host and says the guard can't see or stop the pod (D-141). A request is
repeated only when that is harmless: it never connected, or it only reads (or terminates, which is
idempotent), so a create that may have arrived is never sent twice.
"""

from __future__ import annotations

import asyncio
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

# RunPod's pod ids are lowercase letters and digits (14 characters on the pods seen so far, D-110).
# Loose on length on purpose: this catches a pasted placeholder such as <POD_ID>, not a format
# RunPod could change. A wrong id made the guard pause for 60 minutes on 2026-11-05/06 (D-117).
POD_ID = re.compile(r"^[a-z0-9]{8,32}$")


def plausible_pod_id(value: str) -> bool:
    return POD_ID.match(value) is not None


# Waits between attempts: three attempts within about 3 s. Short on purpose: the guard runs every
# 5 minutes anyway, and gpu.py shouldn't hang.
RETRY_DELAYS_S = (1.0, 2.0)
UNPROTECTED = (
    "the guard cannot see or stop the pod; terminate it in the RunPod console if one is running"
)
_DNS_WORDS = (
    "name or service not known",
    "getaddrinfo failed",
    "nodename nor servname",
    "temporary failure in name resolution",
    "no address associated",
)


def _is_dns(exc: BaseException) -> bool:
    e: BaseException | None = exc
    for _ in range(8):  # httpx wraps httpcore, which wraps the socket error
        if e is None:
            return False
        if isinstance(e, socket.gaierror) or any(w in str(e).lower() for w in _DNS_WORDS):
            return True
        e = e.__cause__ or e.__context__
    return False


def unreachable(host: str, exc: BaseException) -> RunPodError:
    if _is_dns(exc):
        why = (
            f"cannot resolve {host} (DNS lookup failed: the server's DNS, "
            "or the host no longer exists)"
        )
    else:
        why = f"cannot reach {host} ({type(exc).__name__})"
    return RunPodError(f"{why}: {UNPROTECTED}", "unreachable")


class RunPodError(RuntimeError):
    """`kind`: no_pod (404: terminated, or a wrong RUNPOD_POD_ID), key_refused (401/403: the
    key is disabled, deleted or lacks permission), unreachable, rejected (4xx), unclear (RunPod
    queued a create: a pod may appear later), or failed. The first two won't
    fix themselves, so the guard reports them once and backs off (D-064)."""

    def __init__(self, message: str, kind: str = "failed") -> None:
        super().__init__(message)
        self.kind = kind

    @property
    def lasting(self) -> bool:
        return self.kind in ("no_pod", "key_refused")


@dataclass(frozen=True)
class Offer:
    """What RunPod says it has for one GPU type under our filters, before anything is created."""

    gpu_type_id: str  # RunPod's id, e.g. "NVIDIA GeForce RTX 4090"
    name: str  # its display name, e.g. "RTX 4090"
    memory_gb: int | None
    stock: str | None  # High | Medium | Low | None (RunPod's words); None = not reported
    price_per_hr: float | None  # the on-demand GPU price, without disk

    @property
    def available(self) -> bool:
        return self.stock in ("High", "Medium", "Low") and self.price_per_hr is not None


@dataclass(frozen=True)
class PodSpec:
    """The pod a GPU session creates (D-116). The env carries the session's GPU key: it goes to
    RunPod in the request body only, and this object is never printed or logged."""

    name: str
    gpu_type_id: str
    cloud_type: str  # SECURE | COMMUNITY
    data_center_ids: tuple[str, ...]
    image: str
    container_disk_gb: int
    cuda_versions: tuple[str, ...]
    min_download_mbps: int | None
    env: dict[str, str]
    start_cmd: tuple[str, ...]
    # A floor ("13.0" = 13.0 or newer); RunPod matches `cuda_versions` exactly (v2 reference,
    # read 2026-12-12). Send one or the other: v2 refuses both.
    min_cuda_version: str | None = None

    def __repr__(self) -> str:  # never show the env (the key)
        return f"PodSpec(name={self.name!r}, gpu={self.gpu_type_id!r}, cloud={self.cloud_type})"

    def body(self) -> dict[str, Any]:
        """The v2 create body (D-147). v2 has no spot pods (on-demand only, as OMU wants), no pod
        volume unless asked for (none here) and no download-speed filter: `min_download_mbps` is
        kept for the offer's display only and not sent (v2 answers 422 to unknown fields)."""
        gpu: dict[str, Any] = {"id": self.gpu_type_id, "count": 1}
        if self.cuda_versions:
            gpu["allowedCudaVersions"] = list(self.cuda_versions)
        elif self.min_cuda_version:
            gpu["minCudaVersion"] = self.min_cuda_version
        b: dict[str, Any] = {
            "name": self.name,
            "image": self.image,
            "cloud": self.cloud_type,
            "gpu": gpu,
        }
        if self.data_center_ids:
            b["dataCenterIds"] = list(self.data_center_ids)
        b |= {
            "disk": self.container_disk_gb,  # the container disk, GB
            "ports": ["8000/http"],  # HTTP 8000 only, no TCP
            "env": self.env,
            "cmd": list(self.start_cmd),  # v1's dockerStartCmd
        }
        return b


ALIVE = frozenset({"PROVISIONING", "STARTING", "RUNNING"})


@dataclass(frozen=True)
class PodState:
    pod_id: str
    status: str  # v2: PROVISIONING | STARTING | RUNNING | EXITED | ERROR | TERMINATED; or UNKNOWN
    cost_per_hr: float | None
    last_started_at: datetime | None
    gpu: str | None
    created_at: datetime | None = None
    name: str | None = None
    data_center: str | None = None

    @property
    def running(self) -> bool:
        """Alive: being set up, starting or running. v1 reported the desired state (RUNNING at
        once); v2 reports the real one, so a pod that was just created is PROVISIONING. The guard
        must never take that for a stopped pod and terminate it (D-147)."""
        return self.status in ALIVE


def _when(value: Any) -> datetime | None:
    """ISO 8601, or the form the real API returns (seen 2026-10-20):
    `2026-10-20 17:09:03.447 +0000 UTC`."""
    if not value:
        return None
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    text = text.removesuffix(" UTC")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f %z", "%Y-%m-%d %H:%M:%S %z"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


class RunPodClient:
    BASE = "https://api.runpod.io/v2"

    def __init__(
        self,
        api_key: str,
        *,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._http = http or httpx.AsyncClient(base_url=self.BASE, timeout=20.0)
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._sleep = sleep

    async def _send(
        self, method: str, url: str, *, repeatable: bool, json: dict[str, Any] | None = None
    ) -> httpx.Response:
        """One request, tried again after RETRY_DELAYS_S when that is harmless (see the module
        docstring); otherwise, or at the end, a RunPodError that names the host."""
        host = httpx.URL(url).host or self._http.base_url.host or "RunPod"
        for delay in (*RETRY_DELAYS_S, None):
            try:
                return await self._http.request(method, url, headers=self._headers, json=json)
            except httpx.HTTPError as exc:
                never_connected = isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout)
                if delay is None or not (never_connected or repeatable):
                    raise unreachable(host, exc) from None
                await self._sleep(delay)
        raise AssertionError("unreachable")  # the loop always returns or raises

    async def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        r = await self._send(method, path, repeatable=method in ("GET", "DELETE"), json=body)
        return self._read(r)

    @staticmethod
    def _read(r: httpx.Response) -> Any:
        if r.status_code in (401, 403):
            raise RunPodError(
                f"RunPod refused the key ({r.status_code}): it is disabled or deleted, or lacks "
                "permission to read, start and stop pods",
                "key_refused",
            )
        if r.status_code == 404:
            raise RunPodError(
                "RunPod has no such pod: it was terminated, or RUNPOD_POD_ID is wrong. "
                "If the GPU is paused, blank RUNPOD_POD_ID in .env",
                "no_pod",
            )
        if r.status_code >= 400:
            raise RunPodError(
                f"RunPod request failed ({r.status_code}){_said(r)}",
                "rejected" if r.status_code < 500 and r.status_code != 429 else "failed",
            )
        try:
            data: Any = r.json() if r.content else {}
        except ValueError:  # e.g. a non-JSON body on a 2xx: nothing to read
            data = {}
        return data

    async def pod(self, pod_id: str) -> PodState:
        return _pod_state(await self._call("GET", f"/pods/{pod_id}"), pod_id)

    async def pods(self) -> list[PodState]:
        """Every pod on the account (to find a session's pod by its name after an interruption),
        following v2's cursor."""
        out: list[PodState] = []
        cursor: str | None = None
        for _ in range(50):  # 50 pages of up to 1000 pods: far more than this account has
            d = await self._call("GET", "/pods" + (f"?cursor={cursor}" if cursor else ""))
            if not isinstance(d, dict) or not isinstance(d.get("pods"), list):
                # an unreadable answer must never read as "no pods exist" (D-117)
                raise RunPodError("RunPod's pod list could not be read", "unreachable")
            out += [_pod_state(x, str(x.get("id"))) for x in d["pods"] if isinstance(x, dict)]
            page = d.get("pagination") or {}
            cursor = page.get("nextCursor") if page.get("hasNextPage") else None
            if not cursor:
                return out
        raise RunPodError("RunPod's pod list did not end", "failed")

    async def create(self, spec: PodSpec) -> PodState:
        """Create the pod. Money is spent from here on, so callers ask the owner first."""
        r = await self._send("POST", "/pods", repeatable=False, json=spec.body())
        if r.status_code == 202:  # queued: OMU never asks for a queue, but a pod may appear later
            raise RunPodError(
                "RunPod queued the pod instead of creating it; it may still appear", "unclear"
            )
        d = self._read(r)
        if not isinstance(d, dict) or not d.get("id"):
            raise RunPodError("RunPod created no pod (no id in its answer)", "rejected")
        return _pod_state(d, str(d["id"]))

    async def offer(
        self,
        gpu_type_id: str,
        *,
        secure: bool,
        data_center_ids: tuple[str, ...],
        cuda_versions: tuple[str, ...],
        min_download_mbps: int | None,
        min_cuda_version: str | None = None,
    ) -> Offer:
        """Stock and price for one GPU type under the filters the pod is created with, from v2's
        catalog. v2 has no download-speed filter: `min_download_mbps` is not sent."""
        cloud = "SECURE" if secure else "COMMUNITY"
        params = {"include": "AVAILABILITY", "product": "POD", "cloud": cloud, "count": "1"}
        if cuda_versions:
            params["cudaVersions"] = ",".join(cuda_versions)
        elif min_cuda_version:
            params["minCudaVersion"] = min_cuda_version
        d = await self._call("GET", "/catalog/gpus?" + str(httpx.QueryParams(params)))
        types = d.get("gpus") if isinstance(d, dict) else None
        if not isinstance(types, list):
            raise RunPodError("RunPod's GPU list could not be read")
        found = next((t for t in types if isinstance(t, dict) and t.get("id") == gpu_type_id), None)
        if found is None:
            return Offer(gpu_type_id, gpu_type_id, None, None, None)
        price = (found.get("price") or {}).get("secure" if secure else "community")
        if data_center_ids:  # the best stock among our data centres, not RunPod's whole fleet
            ours = [
                str(dc.get("availability"))
                for dc in found.get("dataCenters") or []
                if isinstance(dc, dict) and dc.get("id") in data_center_ids
            ]
            level = max(ours, key=lambda a: _STOCK_ORDER.get(a, 0), default=None)
        else:
            level = found.get("availability")
        return Offer(
            gpu_type_id=gpu_type_id,
            name=str(found.get("name") or gpu_type_id),
            memory_gb=found.get("memory"),
            stock=_STOCK.get(str(level)) if level else None,
            price_per_hr=float(price) if price is not None else None,
        )

    async def start(self, pod_id: str) -> None:
        await self._call("POST", f"/pods/{pod_id}/action", {"action": "start"})

    async def stop(self, pod_id: str) -> None:
        await self._call("POST", f"/pods/{pod_id}/action", {"action": "stop"})

    async def terminate(self, pod_id: str) -> None:
        """Delete the pod and its container disk (RunPod answers 204). Network volumes are
        separate and stay (D-113 change 3)."""
        await self._call("DELETE", f"/pods/{pod_id}")


# v2's availability, in OMU's (and the old GraphQL's) words. NONE is no stock.
_STOCK = {"HIGH": "High", "MEDIUM": "Medium", "LOW": "Low"}
_STOCK_ORDER = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}


def _said(r: httpx.Response) -> str:
    """RunPod's own error text, short, for the owner (it never contains the key)."""
    try:
        d = r.json()
        msg = (
            (d.get("detail") or d.get("title") or d.get("error") or d.get("message"))
            if isinstance(d, dict)
            else d
        )
    except ValueError:
        msg = r.text
    return f": {str(msg)[:200]}" if msg else ""


def _pod_state(d: dict[str, Any], pod_id: str) -> PodState:
    """A v2 Pod (D-147). The GPU's display name isn't on the pod in v2, only its type id."""
    gpu = d.get("gpu") or {}
    rate = d.get("cost")
    return PodState(
        pod_id=pod_id,
        status=str(d.get("status") or "UNKNOWN"),
        cost_per_hr=float(rate) if rate is not None else None,
        last_started_at=_when(d.get("startedAt")),
        gpu=str(gpu.get("id")) if isinstance(gpu, dict) and gpu.get("id") else None,
        created_at=_when(d.get("createdAt")),
        name=d.get("name"),
        data_center=d.get("dataCenterId"),
    )
