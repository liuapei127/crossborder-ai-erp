"""Scope, content fingerprints and the closed vocabulary shared by drafting and review."""
import hashlib
import json
import re
from decimal import Decimal, ROUND_HALF_UP

from fastapi import HTTPException
from sqlalchemy import select

from app.models.entities import Listing, SKU, Store

FIELDS = ('title', 'bullet_points', 'keywords')
PRODUCTS = {
    '桌面双层金属收纳架-黑色': ('Desk Organizer Shelf', 'Desk Organiser Shelf', 'Two-tier design', 'Black'),
    '加厚防滑耐高温厨房硅胶垫-灰色': ('Kitchen Counter Mat', 'Kitchen Worktop Mat', '', 'Gray'),
    '反光防爆冲伸缩宠物牵引绳-5米': ('Pet Leash', 'Pet Lead', 'Retractable design', ''),
    '6件套防水压缩旅行收纳袋-藏青': ('Travel Packing Bags', 'Travel Packing Bags', 'Set of six', 'Navy'),
    '保温杯吸管硅胶保护套配件套装': ('Tumbler and Straw Covers', 'Tumbler and Straw Covers', '', ''),
}
MATERIALS = {'钢':'Steel', '硅胶':'Silicone', '尼龙':'Nylon', '防水尼龙':'Nylon'}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def target(db, user, params, lock=False):
    user.require_module_access('catalog')
    store, code, lid = (params.get(k) for k in ('store_id','sku_code','listing_id'))
    if store is not None:
        user.require_store_access(store)
    if not lid and not code:
        raise ValueError('请指定 SKU 或 Listing')
    q = select(Listing, SKU, Store).join(SKU, Listing.sku_id==SKU.id).join(Store, Listing.store_id==Store.id)
    if '*' not in user.allowed_store_ids and user.role != 'admin':
        q = q.where(Listing.store_id.in_(user.allowed_store_ids))
    if lid:
        q = q.where(Listing.id==lid)
    elif code:
        q = q.where(SKU.sku_code==code)
    if store and not lid:
        q = q.where(Listing.store_id==store)
    rows = db.execute((q.with_for_update() if lock else q).limit(2).execution_options(populate_existing=True)).all()
    if not rows:
        raise PermissionError('未找到授权范围内的 Listing')
    if len(rows)!=1:
        raise ValueError('匹配多条 Listing，请选择店铺和 MSKU')
    row, sku, site = rows[0]
    if params.get('asin',row.asin)!=row.asin or params.get('msku',row.msku)!=row.msku:
        raise ValueError('ASIN 或 MSKU 与所选映射不一致')
    if (code is not None and code!=sku.sku_code) or (store and store!=site.id) or (lid and lid!=row.id):
        raise ValueError('Listing、店铺与 SKU 不匹配')
    if params.get('version_label',row.version_label)!=row.version_label:
        raise HTTPException(409,'版本失效，请刷新')
    t = dict(listing_id=row.id, sku_id=sku.id, sku_code=sku.sku_code, store_id=site.id, store=site.store_code,
             currency=site.currency, market=site.marketplace, asin=row.asin, msku=row.msku, version_label=row.version_label,
             before={k:getattr(row,k) for k in FIELDS})
    t['fingerprint']=digest([t,sku.title,sku.specs_json,sku.status,row.listing_status,row.fnsku,sku.sale_price,sku.currency])
    if len(json.dumps(t,ensure_ascii=False).encode())>11000:
        raise ValueError('原文过长，请先人工整理')
    return t, sku


def size(values, us):
    if not isinstance(values,list) or len(values)!=3 or not all(type(v) in (int,float) and 0.1<=v<=10000 for v in values):
        return None
    scale=Decimal('2.54' if us else '1')
    parts=[str((Decimal(str(v))/scale).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)) for v in values]
    return ' x '.join(parts)+(' in' if us else ' cm')


def catalog(t, sku):
    specs=json.loads(sku.specs_json or '{}')
    us=t['market']=='US'
    name_us,name_uk,style,color=PRODUCTS.get(sku.title, ('','','',''))
    name=name_us if us else name_uk
    material=MATERIALS.get(str(specs.get('material')))
    measured=size(specs.get('product_cm'),us)
    missing=[]
    if not measured:
        missing.append('缺产品实测长宽高 product_cm，包装尺寸不可代用')
    if not name or t['market'] not in ('US','UK'):
        missing.append('品类或站点尚未核验本地用词')
    if not material:
        missing.append('缺可核验材质')
    facts=dict(name=name,material=material,product=measured,packaging=size(specs.get('box_cm'),False),style=style,color=color)
    expected={'桌面双层金属收纳架-黑色':'Steel','加厚防滑耐高温厨房硅胶垫-灰色':'Silicone',
              '6件套防水压缩旅行收纳袋-藏青':'Nylon','保温杯吸管硅胶保护套配件套装':'Silicone'}
    if material and expected.get(sku.title,material)!=material:
        missing.append('SKU 名称和材质记录冲突，需核实实物')
    if len(missing)>int(not measured) or sku.status=='archived':
        return facts, {}, missing+['暂停采纳，先核对主档状态及规格']
    colour='Color' if us else 'Colour'
    color=color if us or color!='Gray' else 'Grey'
    suffix=f', approx. {measured}' if measured else ''
    titles=[f'{material} {name}'+(f', {color}' if color else '')+suffix, f'{name} - {material}'+suffix]
    lines=[f'Material: {material}.']
    if measured:
        lines.append(f'Product dimensions: approx. {measured}.')
    if style:
        lines.append(style+'.')
    if color:
        lines.append(f'{colour}: {color}.')
    lines.append(f'Item type: {name}.')
    if not measured:
        lines.append('Please confirm product measurements before ordering.')
    lines += ['Check the product measurements against your available space before ordering.',
              'Parcel measurements do not establish product fit.']
    words=list(dict.fromkeys((name+' '+material+' '+color).lower().split()))
    return facts,dict(title=titles,bullet_points=lines,keywords=words),missing


def validate(changes,options):
    if not changes or not options or changes.keys()-set(FIELDS):
        raise HTTPException(422,'请选择有事实支持的字段')
    for field,text in changes.items():
        if field=='title':
            valid=text in options[field] and len(text)<=300
        else:
            parts=text.split('\n' if field=='bullet_points' else ' ')
            valid=len(set(parts))==len(parts) and set(parts)<=set(options[field])
            valid=valid and (len(parts)==5 if field=='bullet_points' else len(parts)>=2)
            if field=='bullet_points':
                required=[s for s in options[field] if s.startswith(('Material:', 'Product dimensions:', 'Please confirm'))]
                valid=valid and set(required)<=set(parts)
        if not valid:
            raise HTTPException(422,f'{field} 包含未核实内容，请使用已核实表达或调整顺序')


def dimension_checks(text,facts):
    units={'mm':0.1,'cm':1,'in':2.54,'inches':2.54,'inch':2.54,'"':2.54,'ft':30.48}
    number=r'(\d+(?:\.\d+)?)\s*'
    unit=r'(mm|cm|inches|inch|in|ft|")'
    triples=re.findall((number+unit+r'?\s*[x×*]\s*')*2+number+unit,text)
    def parse(value):
        if not value:
            return []
        *dims,u=value.replace(' x ',' ').split()
        return [float(n)*units[u] for n in dims]
    flags=set()
    for a,u,b,v,c,w in triples:
        if len({u or w,v or w,w})>1:
            flags.add('同一组尺寸混用单位')
        actual=[float(n)*units[m or w] for n,m in ((a,u),(b,v),(c,w))]
        def matches(key):
            ref=parse(facts[key])
            return bool(ref) and all(abs(x-y)<=.03 for x,y in zip(actual,ref))
        if not matches('product'):
            flags.add('疑似使用包装尺寸' if matches('packaging') else '与实测不符或无实测凭证')
    return sorted(flags)


def quality(t,facts):
    title,points,keywords=[t['before'][key] or '' for key in FIELDS]
    count=len([s for s in re.split(r'[;；\n]',points) if s.strip()])
    original=' '.join([title,points,keywords]).lower()
    claims=re.search(r'certified|guarantee|heavy-duty|food-grade|waterproof|bpa.free|fda|100%|lifetime|heat resistant|anti-tangle|\d+\s*(?:oz|ft|cm|mm|in\b|m\b|°)',original)
    materials=set(re.findall(r'\b(steel|silicone|nylon|bamboo|wood|plastic)\b',original))
    conflict=bool(materials-{(facts['material'] or '').lower()})
    overlap=set(re.findall('[a-z]+',keywords.lower())) & set(facts['name'].lower().split())
    dimensions=dimension_checks(original,facts)
    return dict(title_chars=len(title),points=count,keywords=bool(keywords),related=sorted(overlap),
                material_conflict=conflict,verify_claims=bool(claims),dimension_risks=dimensions)
