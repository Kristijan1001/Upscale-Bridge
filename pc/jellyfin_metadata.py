"""Discover subtitles for the exact authorized Jellyfin media source.

This reads JSON metadata only. Returned URLs stay inside the private service;
callers expose their own capabilities instead of publishing Jellyfin tokens.
"""
import ipaddress
import json
import re
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


_TEXT_FORMATS = {"ass": "ass", "ssa": "ssa", "subrip": "srt", "srt": "srt", "webvtt": "vtt", "vtt": "vtt"}
_MAX_METADATA_BYTES = 4 * 1024 * 1024


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _setting(config, key, default=None):
    return config.get(key, default) if isinstance(config, dict) else getattr(config, key, default)


def _origin(parsed):
    return parsed.scheme.lower(), (parsed.hostname or "").lower(), parsed.port or (443 if parsed.scheme == "https" else 80)


def _text_url(origin, item_id, source_id, index, fmt, token, delivery_url):
    path = f"/Videos/{quote(item_id, safe='')}/{quote(source_id, safe='')}/Subtitles/{index}/Stream.{fmt}"
    if isinstance(delivery_url, str) and delivery_url:
        supplied = urlsplit(delivery_url)
        # Metadata may contain remote providers or signed URLs. Only accept an
        # exact same-server, same-item/source/track standard subtitle route.
        same_server = not supplied.netloc or _origin(supplied) == _origin(urlsplit(origin))
        match = re.fullmatch(r"/videos/([^/]+)/([^/]+)/subtitles/(\d+)/(?:\d+/)?stream\.(ass|ssa|srt|vtt)", supplied.path, re.I)
        if (same_server and supplied.scheme in ("", "http", "https") and not supplied.username and not supplied.password
                and match and unquote(match[1]) == item_id and unquote(match[2]) == source_id and int(match[3]) == index):
            path = supplied.path
    # Use only the original authorization and source clock. Never retain a
    # metadata URL's token, cue clipping or generation-specific offsets.
    return origin + path + "?" + urlencode({"api_key": token, "CopyTimestamps": "true", "StartPositionTicks": 0})


def _catalog_from_payload(payload, source_id, item_id, origin, token):
    result = {"sourceMatched": False, "sourceId": source_id, "tracks": [], "status": "source_not_found"}
    sources = payload.get("MediaSources", []) if isinstance(payload, dict) else []
    source = next((row for row in sources if isinstance(row, dict) and row.get("Id") == source_id), None)
    if source is None:
        return result
    streams = source.get("MediaStreams") or []
    subtitles = [row for row in streams if isinstance(row, dict) and row.get("Type") == "Subtitle"]
    seen = set()
    for row in subtitles:
        codec = str(row.get("Codec") or "").lower()
        index = row.get("Index")
        if codec not in _TEXT_FORMATS or isinstance(index, bool) or not isinstance(index, int) or index < 0 or index in seen:
            continue
        seen.add(index)
        language = str(row.get("Language") or "und")
        name = str(row.get("DisplayTitle") or row.get("Title") or f"{language} · {codec.upper()}")
        name = re.sub(r"https?://[^\s\"'<>]+", "[subtitle]", name)[:300]
        result["tracks"].append({
            "sourceStreamIndex": index, "name": name, "language": language, "codec": codec,
            "external": bool(row.get("IsExternal")), "default": bool(row.get("IsDefault")),
            "forced": bool(row.get("IsForced")), "source": "jellyfin-metadata", "timeBase": "source",
            "url": _text_url(origin, item_id, source_id, index, _TEXT_FORMATS[codec], token, row.get("DeliveryUrl")),
        })
    result.update(sourceMatched=True, status="ready" if result["tracks"] else "empty",
                  serverSubtitleCount=len(subtitles), serverExternalSubtitleCount=sum(bool(row.get("IsExternal")) for row in subtitles))
    return result


def discover_subtitle_catalog(config, original_source_url, timeout=4.0):
    """Return text tracks for the URL's exact MediaSourceId, or an empty result.

    The caller supplies its already normalized original URL. Authentication is
    forwarded only to the configured private literal Jellyfin listener. No
    source media, subtitle endpoint or delivery URL is opened by this helper.
    """
    unavailable = {"sourceMatched": False, "sourceId": None, "tracks": [], "status": "metadata_unavailable"}
    try:
        base = urlsplit(_setting(config, "jellyfin_base_url", "http://127.0.0.1:8096"))
        original = urlsplit(original_source_url)
        address = ipaddress.ip_address(base.hostname or "")
        if (base.scheme != "http" or not (address.is_loopback or address.is_private)
                or base.username or base.password or base.query or base.fragment
                or base.path not in ("", "/") or _origin(base) != _origin(original)
                or original.username or original.password or original.fragment):
            return unavailable
        match = re.fullmatch(r"/(?:videos|items)/([a-f0-9-]{32,36})/(?:stream(?:\.[a-z0-9]+)?|download)", original.path, re.I)
        if not match:
            return unavailable
        params = {}
        for key, value in parse_qsl(original.query, keep_blank_values=True):
            key = key.lower()
            if key in params and params[key] != value:
                return unavailable
            params[key] = value
        source_id = params.get("mediasourceid")
        token = params.get("api_key") or params.get("access_token")
        if not source_id or not token or len(source_id) > 1024 or len(token) > 8192 or any(ord(c) < 32 or ord(c) == 127 for c in source_id + token):
            return unavailable
        unavailable["sourceId"] = source_id
        origin = urlunsplit((base.scheme, base.netloc, "", "", ""))
        request = Request(origin + "/Items/" + match[1] + "/PlaybackInfo",
                          headers={"Authorization": 'MediaBrowser Token="' + token + '"', "Accept": "application/json"})
        with build_opener(ProxyHandler({}), _NoRedirects()).open(request, timeout=max(1.0, min(5.0, float(timeout)))) as response:
            raw = response.read(_MAX_METADATA_BYTES + 1)
        if len(raw) > _MAX_METADATA_BYTES:
            return unavailable
        return _catalog_from_payload(json.loads(raw), source_id, match[1], origin, token)
    except Exception:
        # urllib exception strings can contain authenticated URLs. Discovery is
        # optional: the worker's own stream probe remains usable on any failure.
        return unavailable
