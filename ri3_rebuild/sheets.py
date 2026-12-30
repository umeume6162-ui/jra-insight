"""Read-only Google Sheets adapter using existing service account authorization."""
import json
import os
import time

class SheetsReader:
    def __init__(self, session, spreadsheet_id, chunk_rows=100):
        self.session = session
        self.base = "https://sheets.googleapis.com/v4/spreadsheets/" + spreadsheet_id
        self.chunk_rows = chunk_rows
        meta = self._get(self.base, {"fields":"sheets(properties(title,gridProperties(rowCount)))"})
        self.sizes = {s["properties"]["title"]:s["properties"]["gridProperties"]["rowCount"]
                      for s in meta["sheets"]}
    @classmethod
    def from_environment(cls):
        from google.oauth2.service_account import Credentials
        from google.auth.transport.requests import AuthorizedSession
        creds = Credentials.from_service_account_info(
            json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
            scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
        return cls(AuthorizedSession(creds), os.environ["JRA_SHEET_ID"])
    def _get(self, url, params):
        for attempt in range(5):
            r = self.session.get(url, params=params, timeout=90)
            if r.status_code not in (429, 500, 502, 503, 504):
                r.raise_for_status()
                return r.json()
            if attempt == 4:
                r.raise_for_status()
            if r.status_code==429:
                # Per-minute quotas require a real recovery window; do not
                # hammer the API or retry writes blindly.
                retry=r.headers.get("Retry-After","")
                time.sleep(max(20*(attempt+1),min(120,int(retry))) if retry.isdigit() else 20*(attempt+1))
            else:
                time.sleep(2**attempt)
        raise RuntimeError("unreachable")
    def __call__(self, tab):
        from urllib.parse import quote
        size = self.sizes[tab]
        for start in range(1,size+1,self.chunk_rows):
            end = min(size,start+self.chunk_rows-1)
            name = quote(f"'{tab}'!A{start}:I{end}", safe="")
            data = self._get(self.base + "/values/" + name,
                             {"valueRenderOption":"FORMATTED_VALUE"})
            rows = data.get("values",[])
            if start == 1:
                if not rows or rows[0][0] != "race_id" or rows[0][-2:] != ["payload_json","sha256"]:
                    raise ValueError("invalid ledger header")
                rows = rows[1:]
            yield from rows
