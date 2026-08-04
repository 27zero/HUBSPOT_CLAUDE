"""
Run this FIRST, before main.py, to confirm your token and scopes are correct.
Fetches exactly 1 contact and reports the total portal count, without writing
anything to the local database or to HubSpot.

Usage:
  python check_setup.py
"""
import sys
from hs_client import HubSpotClient

REQUIRED_PROPS = ["firstname", "lastname", "email"]


def main():
    print("Checking HubSpot connection and permissions...\n")

    try:
        client = HubSpotClient()
    except RuntimeError as e:
        print(f"FAILED: {e}")
        sys.exit(1)

    try:
        page = client.list_contacts_page(REQUIRED_PROPS, limit=1)
    except Exception as e:
        print(f"FAILED to call the Contacts API: {e}")
        print("\nMost likely causes:")
        print("  - The token is invalid or was revoked.")
        print("  - The Private App is missing the 'crm.objects.contacts.read' scope.")
        print("  - The token has an extra space or was copied incompletely.")
        sys.exit(1)

    results = page.get("results", [])
    if not results:
        print("Connected, but the portal returned 0 contacts. That's unusual - "
              "double check you're pointed at the right HubSpot account.")
        print("\nCan't verify associations-read scope without a sample contact, "
              "but the connection itself works.")
        return

    sample = results[0]
    print("SUCCESS - connected to HubSpot.")
    print(f"  Sample contact id: {sample['id']}")
    print(f"  Sample properties: {sample.get('properties')}")

    # Check write scope by attempting a harmless no-op-ish call pattern is risky
    # (we don't want to actually write during a check). Instead just confirm the
    # associations read endpoint works, since duplicate merge review needs it.
    try:
        client.get_associations(sample["id"], "deals")
        print("  Associations read: OK")
    except Exception as e:
        print(f"  WARNING: could not read associations ({e}). "
              f"Merge recommendations may be incomplete without "
              f"'crm.objects.deals.read' / 'crm.objects.tickets.read' scopes.")

    print("\nAll good. You can now run: python main.py")


if __name__ == "__main__":
    main()
