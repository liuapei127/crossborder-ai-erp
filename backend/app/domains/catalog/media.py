"""Local artwork library. Preparing a Listing never publishes to a marketplace."""
import base64
import sqlite3
from contextlib import closing
from io import BytesIO
from typing import Literal

from fastapi import Depends, HTTPException, UploadFile
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from app.core.config import BASE_DIR, settings
from app.models.entities import Listing, SKU

MEDIA_DB = BASE_DIR / 'data' / f'artwork-{settings.app_env}-{settings.database_target}.db'


def storage():
    MEDIA_DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(MEDIA_DB, check_same_thread=False)) as db, db:
        db.row_factory = sqlite3.Row
        db.executescript('''
          CREATE TABLE IF NOT EXISTS artwork(
            id INTEGER PRIMARY KEY, store TEXT, sku TEXT, kind TEXT, image BLOB, thumb BLOB,
            author TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, state TEXT DEFAULT 'pending',
            reviewer TEXT, reason TEXT, reviewed TEXT);
          CREATE INDEX IF NOT EXISTS by_product ON artwork(store,sku);
          CREATE TABLE IF NOT EXISTS releases(
            id INTEGER PRIMARY KEY, listing TEXT, version TEXT, artwork INTEGER,
            actor TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
        ''')
        yield db


def encode(im, size):
    out = BytesIO()
    ImageOps.contain(im, (size, size)).save(out, 'JPEG', quality=90)
    return out.getvalue()


def jpeg(blob):
    return 'data:image/jpeg;base64,' + base64.b64encode(blob).decode()


class Decision(BaseModel):
    action: Literal['approve', 'reject', 'prepare']
    reason: str = Field(default='', max_length=200)
    listing: str = ''
    version: str | None = None


def install(router, scope_dependency):
    def context(sku_id: str, store_id: str, scope=Depends(scope_dependency)):
        user = scope.user
        user.require_module_access('catalog')
        user.require_store_access(store_id)
        sku = scope.db.get(SKU, sku_id)
        if not sku or store_id not in scope.stores:
            raise HTTPException(404, '商品或店铺不存在')
        scope.require_sku(sku)
        listings = scope.listing_items([sku.id], store_id)
        if not listings and not scope.unrestricted:
            raise HTTPException(403, '当前店铺没有该商品的 Listing')
        admin = user.role == 'admin'
        rights = dict(upload=admin or user.role == 'buyer' and user.can_do_action('purchase'),
                      edit=admin or user.role == 'operator' and user.can_do_action('listing'),
                      review=admin or user.role == 'pm' and user.can_do_action('listing'))
        return scope, sku, rights, listings

    path = '/skus/{sku_id}/media/{store_id}'

    @router.get(path)
    def gallery(store_id: str, ctx=Depends(context), db=Depends(storage)):
        scope, sku, rights, listings = ctx
        items = db.execute('''SELECT id,kind,thumb,author,created,state,reviewer,reason,reviewed
            FROM artwork WHERE store=? AND sku=? ORDER BY id DESC''', (store_id, sku.id))
        releases = []
        for row in listings:
            last = db.execute('''SELECT r.* FROM releases r JOIN artwork a ON a.id=r.artwork
                WHERE listing=? AND a.store=? AND a.sku=? ORDER BY r.id DESC LIMIT 1''',
                (row['id'], store_id, sku.id)).fetchone()
            if last:
                releases.append(dict(last))
        return dict(rights=rights, releases=releases, items=[
            dict(dict(i), thumb=jpeg(i['thumb']), own=i['author']==scope.user.user_id) for i in items])

    @router.post(path)
    def upload(store_id: str, file: UploadFile, kind: Literal['原图','主图','场景图','细节图','尺寸图','包装图'],
               square: bool = False, ctx=Depends(context), db=Depends(storage)):
        scope, sku, rights, _ = ctx
        if not rights['edit'] and not (rights['upload'] and kind == '原图' and not square):
            raise HTTPException(403, '没有该类型的上传权限')
        raw = file.file.read(8*1024*1024+1)
        if len(raw)>8*1024*1024:
            raise HTTPException(413, '图片不能超过 8 MB')
        try:
            with Image.open(BytesIO(raw), formats=['JPEG','PNG','WEBP']) as src:
                if src.width*src.height > 16000000 or getattr(src,'is_animated',False):
                    raise ValueError
                im = ImageOps.exif_transpose(src).convert('RGBA')
                im.thumbnail((2000,2000))
                rgb = Image.new('RGB', im.size, 'white')
                rgb.paste(im, mask=im.getchannel('A'))
                if square:
                    rgb = ImageOps.pad(rgb,(1600,1600),color='white')
        except (OSError, ValueError, Image.DecompressionBombError):
            raise HTTPException(422, '请上传不超过 1600 万像素的 JPG、PNG 或 WebP 静态图片')
        cur = db.execute('INSERT INTO artwork(store,sku,kind,image,thumb,author) VALUES(?,?,?,?,?,?)',
                         (store_id,sku.id,kind,encode(rgb,max(rgb.size)),encode(rgb,180),scope.user.user_id))
        return {'id':cur.lastrowid}

    @router.get(path+'/{asset_id}')
    def preview(store_id: str, asset_id: int, ctx=Depends(context), db=Depends(storage)):
        item = db.execute('SELECT image FROM artwork WHERE id=? AND store=? AND sku=?',
                          (asset_id,store_id,ctx[1].id)).fetchone()
        if not item:
            raise HTTPException(404,'素材不存在')
        return {'image':jpeg(item['image'])}

    @router.post(path+'/brief')
    def brief(ctx=Depends(context)):
        if not ctx[2]['edit']:
            raise HTTPException(403,'仅运营可生成制图建议')
        from app.ai.llm import invoke_qwen_text
        title = ctx[1].title
        text, model = invoke_qwen_text('根据商品名提供主图、场景图和细节图拍摄建议，限150字。不要编造参数或功效。',
            title, fallback_text=f'{title}：白底完整展示实物和随附配件；场景图呈现实际使用方式；细节图突出材质和连接处。尺寸以实测为准。', timeout=12)
        return dict(text=text,model=model)

    @router.post(path+'/{asset_id}')
    def decide(store_id: str, asset_id: int, data: Decision, ctx=Depends(context), db=Depends(storage)):
        scope, sku, rights, _ = ctx
        uid = scope.user.user_id
        key = (asset_id,store_id,sku.id)
        if data.action == 'prepare':
            if not rights['edit']:
                raise HTTPException(403,'仅运营可准备上架')
            row = scope.db.get(Listing,data.listing,with_for_update=True)
            if not row or row.store_id!=store_id or row.sku_id!=sku.id or row.version_label!=data.version:
                raise HTTPException(409,'Listing 不匹配或已更新，请刷新')
            if not db.execute("SELECT 1 FROM artwork WHERE id=? AND store=? AND sku=? AND state='approved' AND kind='主图'",key).fetchone():
                raise HTTPException(409,'必须选择已通过审核的主图')
            db.execute('INSERT INTO releases(listing,version,artwork,actor) VALUES(?,?,?,?)',
                       (row.id,row.version_label,asset_id,uid))
        else:
            if not rights['review']:
                raise HTTPException(403,'仅 PM 可审核')
            if data.action=='reject' and not data.reason.strip():
                raise HTTPException(422,'请填写退回原因')
            state = 'approved' if data.action=='approve' else 'rejected'
            cur = db.execute('''UPDATE artwork SET state=?,reviewer=?,reason=?,reviewed=CURRENT_TIMESTAMP
                WHERE id=? AND store=? AND sku=? AND state='pending' AND author<>?''',
                (state,uid,data.reason,*key,uid))
            if not cur.rowcount:
                raise HTTPException(409,'不能自审或重复审核，请刷新')
        return {'ok':True}
