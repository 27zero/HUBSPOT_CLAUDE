"""
HubSpot API client with rate-limit handling, retries, and cursor pagination.
Requires: HUBSPOT_TOKEN environment variable (Private App access token with
crm.objects.contacts.read/write, crm.objects.companies.read,
crm.objects.deals.read, crm.objects.tickets.read scopes).
"""

import os
import time
import requests

try:
    from dotenv import load_dotenv

    load_dotenv()  # silently loads a local .env file if present, no-op otherwise
except ImportError:
    pass

BASE_URL = "https://api.hubapi.com"


class HubSpotClient:
    def __init__(self, token=None, max_retries=6, timeout=30):
        self.token = token or os.environ.get("HUBSPOT_TOKEN")
        if not self.token:
            raise RuntimeError(
                "No HubSpot token found. Set it either by creating a .env file "
                "(copy .env.example to .env and fill it in) or by running "
                "`export HUBSPOT_TOKEN=pat-...` before starting the pipeline."
            )
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            }
        )
        self.max_retries = max_retries
        self.timeout = timeout

    def _request(self, method, path, **kwargs):
        url = f"{BASE_URL}{path}"
        attempt = 0
        while True:
            attempt += 1
            try:
                resp = self.session.request(method, url, timeout=self.timeout, **kwargs)
            except requests.exceptions.RequestException as e:
                if attempt >= self.max_retries:
                    raise
                sleep_s = min(2**attempt, 60)
                print(
                    f"  [network error: {e}] retrying in {sleep_s}s (attempt {attempt})"
                )
                time.sleep(sleep_s)
                continue

            if resp.status_code == 429:
                # Rate limited - respect Retry-After if present
                retry_after = int(resp.headers.get("Retry-After", 2**attempt))
                if attempt >= self.max_retries:
                    resp.raise_for_status()
                print(
                    f"  [429 rate limited] sleeping {retry_after}s (attempt {attempt})"
                )
                time.sleep(retry_after)
                continue

            if resp.status_code >= 500:
                if attempt >= self.max_retries:
                    resp.raise_for_status()
                sleep_s = min(2**attempt, 60)
                print(
                    f"  [{resp.status_code} server error] retrying in {sleep_s}s (attempt {attempt})"
                )
                time.sleep(sleep_s)
                continue

            if resp.status_code >= 400:
                # Don't retry on 4xx (except 429 handled above) - surface immediately
                print(f"  [HTTP {resp.status_code}] {resp.text[:500]}")
                resp.raise_for_status()

            return resp

    def list_contacts_page(self, properties, after=None, limit=100):
        params = {
            "limit": limit,
            "properties": ",".join(properties),
            "archived": "false",
        }
        if after:
            params["after"] = after
        resp = self._request("GET", "/crm/v3/objects/contacts", params=params)
        return resp.json()

    def get_total_contact_count(self):
        """Uses the Search API purely to read the accurate 'total' field.
        (Search pagination itself is capped at 10k offset, but the reported
        total count is accurate for the full portal - we never page through
        search results, only read this one number.)"""
        body = {"limit": 1, "properties": ["email"]}
        resp = self._request("POST", "/crm/v3/objects/contacts/search", json=body)
        return resp.json().get("total")

    def get_associations(self, contact_id, to_object_type):
        """to_object_type: 'deals' | 'tickets' | 'companies' | 'notes'"""
        resp = self._request(
            "GET",
            f"/crm/v3/objects/contacts/{contact_id}/associations/{to_object_type}",
        )
        return resp.json().get("results", [])

    def update_contact(self, contact_id, properties):
        body = {"properties": properties}

        print(f"\nPATCH contact {contact_id}")
        print(body)

        resp = self._request(
            "PATCH", f"/crm/v3/objects/contacts/{contact_id}", json=body
        )

        data = resp.json()

        print("HubSpot returned:")
        print(data)
        return data


    def get_contact(self, contact_id, properties=None):
        params = {}
        if properties:
            params["properties"] = ",".join(properties)
        resp = self._request("GET", f"/crm/v3/objects/contacts/{contact_id}", params=params)
        return resp.json()

    def merge_contacts(self, primary_id, id_to_merge):
        body = {"primaryObjectId": str(primary_id), "objectIdToMerge": str(id_to_merge)}
        resp = self._request("POST", "/crm/v3/objects/contacts/merge", json=body)
        return resp.json()

    def batch_read_contacts(self, ids, properties):
        body = {
            "inputs": [{"id": str(i)} for i in ids],
            "properties": properties,
        }
        resp = self._request("POST", "/crm/v3/objects/contacts/batch/read", json=body)
        return resp.json().get("results", [])
