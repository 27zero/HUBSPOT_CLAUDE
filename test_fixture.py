from db import get_conn, upsert_contact, save_checkpoint

conn = get_conn()

test_contacts = [
    {'id': '1', 'properties': {'firstname': 'Ana', 'lastname': 'Perez', 'email': 'dup@test.edu', 'hs_email_domain': 'test.edu', 'company': 'Test U', 'hubspot_owner_id': '1', 'createdate': '2020-01-01T00:00:00Z'}},
    {'id': '2', 'properties': {'firstname': 'Ana', 'lastname': 'Perez', 'email': 'dup@test.edu', 'hs_email_domain': 'test.edu', 'company': 'Test U', 'hubspot_owner_id': '1', 'createdate': '2021-01-01T00:00:00Z'}},
    {'id': '3', 'properties': {'firstname': 'Carlos', 'lastname': 'Mendez', 'email': 'c.mendez@uni.edu', 'hs_email_domain': 'uni.edu', 'company': 'Uni', 'hubspot_owner_id': '2', 'createdate': '2020-05-01T00:00:00Z'}},
    {'id': '4', 'properties': {'firstname': 'Carlos', 'lastname': 'Mendez', 'email': 'carlos.mendez@uni.edu', 'hs_email_domain': 'uni.edu', 'company': 'Uni', 'hubspot_owner_id': '2', 'createdate': '2021-05-01T00:00:00Z'}},
    {'id': '5', 'properties': {'firstname': 'John', 'lastname': 'Smith', 'email': 'jsmith@alpha.edu', 'hs_email_domain': 'alpha.edu', 'company': 'Alpha U'}},
    {'id': '6', 'properties': {'firstname': 'John', 'lastname': 'Smith', 'email': 'jsmith@beta.edu', 'hs_email_domain': 'beta.edu', 'company': 'Beta U'}},
    {'id': '7', 'properties': {'firstname': 'Maria', 'lastname': 'Lopez', 'phone': '5551234567', 'email': 'maria@shared.edu', 'hs_email_domain': 'shared.edu'}},
    {'id': '8', 'properties': {'firstname': 'Pedro', 'lastname': 'Diaz', 'phone': '5551234567', 'email': 'pedro@shared.edu', 'hs_email_domain': 'shared.edu'}},
    {'id': '9', 'properties': {'firstname': 'Stephanie', 'lastname': 'Nguyen', 'email': 's.nguyen@corp.com', 'company': 'Corp Co'}},
    {'id': '10', 'properties': {'firstname': 'Stephanie', 'lastname': 'Nguyenn', 'email': 'steph.n@corp.com', 'company': 'Corp Co'}},
    {'id': '11', 'properties': {'firstname': 'JUAN', 'lastname': '  garcia  ', 'email': 'juan@x.edu'}},
    {'id': '12', 'properties': {'firstname': 'maria jose', 'lastname': 'MacLeod', 'email': 'mj@x.edu'}},
    {'id': '13', 'properties': {'firstname': "O'Connor", 'lastname': 'van der Berg', 'email': 'oc@x.edu'}},
    {'id': '14', 'properties': {'firstname': 'sAMEER', 'lastname': 'kumar!!', 'email': 'sk@x.edu'}},
    {'id': '15', 'properties': {'firstname': '', 'lastname': '', 'email': '', 'phone': 'n/a'}},
    {'id': '16', 'properties': {'firstname': 'Bad', 'lastname': 'Email', 'email': 'not-an-email'}},
]

for c in test_contacts:
    upsert_contact(conn, c)
save_checkpoint(conn, None, len(test_contacts), complete=True)
conn.commit()
conn.close()
print(f"Inserted {len(test_contacts)} synthetic test contacts.")
