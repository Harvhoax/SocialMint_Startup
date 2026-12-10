"""Instagram Reels publishing through the official Graph API (free; the app needs Meta review).

Flow, with the video uploaded straight from this machine (no public video URL needed):
  1. POST /{ig-user}/media  media_type=REELS, upload_type=resumable, caption  -> container
  2. POST rupload.facebook.com/ig-api-upload/{ver}/{container}  (the MP4 bytes)
  3. GET  /{container}?fields=status_code  until FINISHED (or ERROR / EXPIRED)
  4. POST /{ig-user}/media_publish  creation_id=container                     -> media id
  5. GET  /{media}?fields=permalink

Limits worth knowing: accounts may publish a limited number of posts per rolling 24 hours
(check /content_publishing_limit), and the API cannot attach Instagram's music library:
music must already be in the video and licensed for commercial use.
Tokens are never logged or included in errors.
"""

import time
from dataclasses import dataclass
from pathlib import Path

import httpx


class InstagramError(RuntimeError):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class Published:
    media_id: str
    permalink: str | None


class InstagramClient:
    def __init__(self, token: str, user_id: str, login: str = "instagram",
                 version: str = "v21.0", http: httpx.Client | None = None):
        if not token or not user_id:
            raise InstagramError("Instagram is not configured for this client "
                                 "(MINTFLOW_INSTAGRAM_TOKENS in .env and instagram_user_id)")
        host = "graph.instagram.com" if login == "instagram" else "graph.facebook.com"
        self._base = f"https://{host}/{version}"
        self._version = version
        self._token, self.user_id = token, user_id
        self._http = http or httpx.Client(timeout=httpx.Timeout(60, write=600))

    def _req(self, method: str, url: str, **kw) -> dict:
        headers = {"Authorization": f"Bearer {self._token}", **kw.pop("headers", {})}
        try:
            r = self._http.request(method, url, headers=headers, **kw)
        except httpx.HTTPError as exc:
            raise InstagramError(f"Instagram request failed: {type(exc).__name__}",
                                 retryable=True) from None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or "error" in body:
            err = body.get("error", {}) if isinstance(body, dict) else {}
            msg = str(err.get("message") or r.text[:200]).replace(self._token, "***")
            # 5xx, throttling (4, 17, 32, 613) and transient flags can be retried later
            retry = r.status_code >= 500 or err.get("is_transient") or \
                err.get("code") in (1, 2, 4, 17, 32, 613)
            raise InstagramError(f"Instagram {r.status_code}: {msg}", retryable=bool(retry))
        return body

    def account(self) -> dict:
        return self._req("GET", f"{self._base}/{self.user_id}",
                         params={"fields": "id,username"})

    def publishing_quota(self) -> dict:
        data = self._req("GET", f"{self._base}/{self.user_id}/content_publishing_limit",
                         params={"fields": "quota_usage,config"}).get("data") or [{}]
        return data[0]

    def create_container(self, caption: str, share_to_feed: bool = True) -> tuple[str, str]:
        body = self._req("POST", f"{self._base}/{self.user_id}/media", data={
            "media_type": "REELS", "upload_type": "resumable", "caption": caption,
            "share_to_feed": "true" if share_to_feed else "false"})
        cid = body["id"]
        uri = body.get("uri") or \
            f"https://rupload.facebook.com/ig-api-upload/{self._version}/{cid}"
        return cid, uri

    def upload(self, uri: str, video: Path) -> None:
        data = video.read_bytes()
        body = self._req("POST", uri, content=data, headers={
            "Authorization": f"OAuth {self._token}", "offset": "0",
            "file_size": str(len(data))})
        if body.get("success") is False:
            raise InstagramError("Instagram upload was not accepted", retryable=True)

    def status(self, container_id: str) -> str:
        return self._req("GET", f"{self._base}/{container_id}",
                         params={"fields": "status_code,status"}).get("status_code", "")

    def wait_ready(self, container_id: str, timeout_s: float = 600, every_s: float = 10,
                   sleep=time.sleep) -> None:
        waited = 0.0
        while True:
            code = self.status(container_id)
            if code in ("FINISHED", "PUBLISHED"):
                return
            if code in ("ERROR", "EXPIRED"):
                raise InstagramError(f"Instagram could not process the video ({code})")
            if waited >= timeout_s:
                raise InstagramError("Instagram is still processing the video",
                                     retryable=True)
            sleep(every_s)
            waited += every_s

    def publish(self, container_id: str) -> Published:
        mid = self._req("POST", f"{self._base}/{self.user_id}/media_publish",
                        data={"creation_id": container_id})["id"]
        try:
            link = self._req("GET", f"{self._base}/{mid}",
                             params={"fields": "permalink"}).get("permalink")
        except InstagramError:
            link = None  # published; the link can be fetched later
        return Published(mid, link)

    def insights(self, media_id: str,
                 metrics: str = "reach,views,likes,comments,shares,saved,"
                                "total_interactions") -> dict:
        data = self._req("GET", f"{self._base}/{media_id}/insights",
                         params={"metric": metrics}).get("data", [])
        out = {}
        for m in data:
            values = m.get("values") or [{}]
            out[m["name"]] = m.get("total_value", {}).get("value", values[0].get("value"))
        return out
