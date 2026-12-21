from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image

from app.domains.catalog import media
from app.main import app
from app.seed import UK


def test_artwork_flow(fresh_demo_db, tmp_path, monkeypatch):
    monkeypatch.setattr(media, 'MEDIA_DB', tmp_path / 'media.db')
    client = TestClient(app)
    ops = {'X-Demo-User': 'us_ops'}
    buyer = {'X-Demo-User': 'buyer_li'}
    pm = {'X-Demo-User': 'pm_chen'}
    row = client.get('/api/catalog/listings', headers=ops).json()['items'][0]
    base = f"/api/catalog/skus/{row['sku_id']}/media/"
    url = base + row['store_id']
    assert client.get(base + UK, headers=ops).status_code == 403
    buf = BytesIO()
    Image.new('RGB', (64, 50)).save(buf, 'PNG')
    files = {'file': ('a.png', buf.getvalue(), 'image/png')}
    assert client.post(url+'?kind=原图', files=files, headers=buyer).is_success
    main = url+'?kind=主图&square=true'
    assert client.post(main, files=files, headers=buyer).status_code == 403
    assert client.post(main, files={'file':('bad.png',b'bad')}, headers=ops).status_code == 422
    aid = client.post(main, files=files, headers=ops).json()['id']
    target = f'{url}/{aid}'
    prepare = dict(action='prepare', listing=row['id'], version=row['version_label'])
    assert client.post(target, json=prepare, headers=ops).status_code == 409
    approve = dict(action='approve')
    assert client.post(target, json=approve, headers=ops).status_code == 403
    assert client.post(target, json=approve, headers=pm).is_success
    assert client.post(target, json=approve, headers=pm).status_code == 409
    assert client.post(target, json=prepare, headers=pm).status_code == 403
    assert client.post(target, json={**prepare,'version':'old'}, headers=ops).status_code == 409
    assert client.post(target, json=prepare, headers=ops).is_success
    assert client.get(url, headers=ops).json()['releases'][0]['artwork'] == aid
