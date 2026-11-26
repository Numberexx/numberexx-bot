"""AccHub Freelancer API client (stdlib only).

Docs: https://acchub.io/docs
Base: https://acchub.io/api  — API key is a URL path segment.
Endpoints used by the bot:
  GET /freelancer/get-data/{key}                       -> countries / operators / series / providers
  GET /freelancer/get-number/{key}/{country_id}[/{operator_id}]  (or ?series_id= / ?provider_id= / ?prefix_value=)
  GET /freelancer/otp/get-otp/{key}/{phone_number}     -> latest OTP records for a number
  GET /freelancer/otp/get-otp-history/{key}            -> OTP history
"""
import json
import urllib.request
import urllib.error
import urllib.parse


class AccHubError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class AccHubClient:
    def __init__(self, api_key, base_url="https://acchub.io/api", timeout=30):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _get(self, path, params=None):
        url = f"{self.base_url}/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={
            "Accept": "application/json",
            # NOTE: the default Python-urllib user-agent is blocked by
            # acchub.io's Cloudflare (Error 1010) — a named UA is required.
            "User-Agent": "AccHubTelegramBot/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace") if e.fp else ""
            msg = body
            try:
                parsed = json.loads(body)
                msg = parsed.get("message") or body
            except Exception:
                pass
            raise AccHubError(str(msg) or f"HTTP {e.code}", status=e.code)
        except urllib.error.URLError as e:
            raise AccHubError(f"Network error: {e.reason}")
        try:
            return json.loads(body)
        except Exception:
            raise AccHubError("Invalid JSON response from AccHub")

    # ---- reference data -------------------------------------------------
    def get_data(self, include=None, country_id=None):
        params = {}
        if include:
            params["include"] = include
        if country_id is not None:
            params["country_id"] = country_id
        data = self._get(f"freelancer/get-data/{self.api_key}", params or None)
        if isinstance(data, dict) and data.get("status") == "error":
            raise AccHubError(data.get("message", "AccHub error"))
        return data

    @staticmethod
    def _section(data, key):
        """get-data wraps each section as {"status":..,"data":[...]} inside data."""
        try:
            section = data["data"][key]
            if isinstance(section, dict):
                return section.get("data") or []
            return section or []
        except Exception:
            return []

    def countries(self, data=None):
        data = data if data is not None else self.get_data(include="available-countries")
        return [c for c in self._section(data, "availableCountries") if c.get("active", True)]

    def operators(self, country_id=None, data=None):
        if data is None:
            data = self.get_data(include="available-operators", country_id=country_id)
        ops = self._section(data, "availableOperators")
        if country_id is not None:
            ops = [o for o in ops if str(o.get("country_id")) == str(country_id)]
        return [o for o in ops if o.get("active", True)]

    def series(self, country_id=None, data=None):
        if data is None:
            data = self.get_data(include="available-series", country_id=country_id)
        items = self._section(data, "availableSeries")
        if country_id is not None:
            items = [s for s in items if str(s.get("country_id")) == str(country_id)]
        return [s for s in items if s.get("active", True)]

    def providers(self, country_id=None, data=None):
        if data is None:
            data = self.get_data(include="available-providers", country_id=country_id)
        items = self._section(data, "availableProviders")
        if country_id is not None:
            items = [p for p in items if str(p.get("country_id")) == str(country_id)]
        return [p for p in items if p.get("active", True)]

    # ---- numbers --------------------------------------------------------
    def get_number(self, country_id, operator_id=None, series_id=None,
                   provider_id=None, prefix_value=None):
        path = f"freelancer/get-number/{self.api_key}/{country_id}"
        params = {}
        if operator_id is not None:
            path += f"/{operator_id}"
        elif series_id is not None:
            params["series_id"] = series_id
        elif provider_id is not None:
            params["provider_id"] = provider_id
        elif prefix_value is not None:
            params["prefix_value"] = prefix_value
        data = self._get(path, params or None)
        if isinstance(data, dict) and data.get("status") == "error":
            raise AccHubError(data.get("message", "Could not get a number"))
        return data

    # ---- OTP ------------------------------------------------------------
    def get_otp(self, phone_number=None, limit=10):
        path = f"freelancer/otp/get-otp/{self.api_key}"
        if phone_number:
            path += "/" + urllib.parse.quote(str(phone_number), safe="+")
        try:
            data = self._get(path, {"limit": limit})
        except AccHubError as e:
            if e.status == 404:  # no OTP records yet — not an error for the bot
                return []
            raise
        if isinstance(data, dict):
            if data.get("status") == "error":
                return []
            return data.get("data") or []
        return data or []

    def get_otp_history(self, page=1, limit=50):
        data = self._get(f"freelancer/otp/get-otp-history/{self.api_key}",
                         {"page": page, "limit": limit})
        if isinstance(data, dict):
            return data.get("data") or []
        return data or []
