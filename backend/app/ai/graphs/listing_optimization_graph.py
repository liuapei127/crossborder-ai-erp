"""Two bounded Qwen turns. No database connection is held during generation."""
import json
import re
from datetime import date
from time import monotonic

from langgraph.graph import StateGraph, START, END
from sqlalchemy.orm import Session

from app.ai.schemas import AIScenarioResponse
from app.domains.catalog.listing_optimization.facts import FIELDS, catalog, quality, target, validate, digest
from app.domains.catalog.listing_optimization.signals import MODULES, available, read


def run(db,user,params,invoke):
    bind=db.get_bind()
    if params.get('extra'):
        raise ValueError('不支持附加范围')
    t,sku=target(db,user,params)
    facts,options,missing=catalog(t,sku)
    checks=quality(t,facts)
    db.rollback()
    evidence={'L':checks,'P':facts}
    allowed=available(user)
    notes=['同店 SKU 信号非单条 MSKU 归因；写作建议非平台规则。缺访问和实验数据，不推算转化、排名或收益。']
    notes.extend(f'{k} 权限受限' for k in MODULES if k not in allowed)
    trace=[]
    start=monotonic()
    focus=[tag for tag,pattern in [('尺寸','尺寸|size'),('差评','差评|退货|买家'),('竞品','竞品'),('搜索','搜索|广告'),('销售','销量|销售')]
           if re.search(pattern,params.get('question') or '',re.I)]
    context=dict(sku=t['sku_code'] if re.fullmatch('SKU-[A-Z0-9-]{1,24}',t['sku_code']) else 'SKU',
                 market=t['market'],focus=focus,missing=missing,evidence=evidence)

    def step(node,text,at,status='ok'):
        trace.append(dict(node=node,summary=f'{text} · {round((monotonic()-at)*1000)}ms',status=status))

    def ask(node,rule,payload):
        at=monotonic()
        label='模型超时或不可用'
        try:
            raw,label=invoke('你是本地化商品编辑。只返回一个 JSON 对象，无解释或代码围栏。'+rule,
                             json.dumps(payload,ensure_ascii=False),timeout=18,fallback_text='{}')
            if not label.startswith(('qwen:', 'mock:')):
                raise ValueError
            obj=json.loads(raw.strip().removeprefix('```json').removesuffix('```'))
            if not isinstance(obj,dict) or monotonic()-start>40:
                raise ValueError
            step(node,label,at)
            return obj,label
        except (ValueError,TimeoutError):
            step(node,label,at,'fallback')
            return {},label

    def plan(state):
        obj,label=ask('plan','根据资料缺口选择最有帮助的只读工具并排序。feedback=差评退货，sales=销量，search=广告搜索词，peers=竞品。仅从 allowed 中选，返回 {"tools":["feedback","search"]} 格式。',dict(context,allowed=allowed))
        tools=obj.get('tools')
        if set(obj)!={'tools'} or not isinstance(tools,list) or not tools or len(tools)>4 or any(k not in allowed for k in tools):
            notes.append('规划降级：'+label+'，无有效工具列表，按权限规则补查')
            return {'tools':allowed,'fallback':True}
        return {'tools':list(dict.fromkeys(tools)),'fallback':False}

    def collect(state):
        for key in state['tools']:
            at=monotonic()
            with Session(bind) as reader:
                current,product=target(reader,user,params)
                if current!=t:
                    raise ValueError('目标变化，请刷新')
                evidence[key]=read(reader,user,t,product,key)
            step('read_'+key,'规则补查' if state['fallback'] else '模型选取',at)
        return state

    def compose(state):
        if not options:
            return {'changes':{},'model':'deterministic-fallback','refs':['L','P']}
        if not state['fallback']:
            rule=('根据证据选择本站标题、五点顺序和相关关键词。所有数组使用从0开始的不重复下标，标题取1个整数，五点取5个，关键词至少2个。'
                  '五点必须包含 Material 及 Product dimensions 或 Please confirm。refs必须含L和P；仅有尺寸投诉时可加feedback，仅有搜索词时可加search。'
                  '格式 {"title":0,"bullet_points":[0,1,2,3,4],"keywords":[0,1],"refs":["L","P"]}')
            obj,label=ask('compose',rule,dict(context,options=options))
            try:
                refs=obj.pop('refs')
                if not isinstance(refs,list) or not {'L','P'}<=set(refs)<=valid_refs() or len(refs)!=len(set(refs)) or set(obj)!=set(FIELDS):
                    raise ValueError
                result={}
                for k,idx in obj.items():
                    indices=[idx] if k=='title' else idx
                    if not isinstance(indices,list) or not all(type(i)==int and 0<=i<len(options[k]) for i in indices):
                        raise ValueError
                    result[k]=('\n' if k=='bullet_points' else ' ').join(options[k][i] for i in indices)
                validate(result,options)
                return {'changes':result,'model':label,'refs':refs}
            except Exception:
                notes.append('文案降级：引用或字段未通过校验，已弃用模型结果')
        return {'changes':dict(title=options['title'][0],bullet_points='\n'.join(options['bullet_points'][:5]),
                               keywords=' '.join(options['keywords'])),'model':'deterministic-fallback','refs':sorted(valid_refs())}

    def valid_refs():
        result={'L','P'}
        feedback=evidence.get('feedback',{})
        if feedback.get('size_returns') or feedback.get('size_low_reviews'):
            result.add('feedback')
        if evidence.get('search'):
            result.add('search')
        return result

    graph=StateGraph(dict)
    graph.add_node('plan',plan)
    graph.add_node('collect',collect)
    graph.add_node('compose',compose)
    graph.add_edge(START,'plan')
    graph.add_edge('plan','collect')
    graph.add_edge('collect','compose')
    graph.add_edge('compose',END)
    final=graph.compile().invoke({},config={'recursion_limit':5})
    current,product=target(db,user,params)
    if current!=t or any(read(db,user,t,product,k)!=evidence[k] for k in allowed if k in evidence):
        raise ValueError('调查期间数据变化，请刷新后重试')
    changes=final['changes']
    refs=final['refs']
    findings=[]
    def add(title,detail,ids,level='medium'):
        priority={'high':'P0','medium':'P1','info':'P2'}[level]
        findings.append(dict(title=f'{priority} · {title}',detail=detail,evidence_ids=ids,severity=level,sku_code=t['sku_code']))
    if checks['dimension_risks']:
        add('尺寸核对','；'.join(checks['dimension_risks'])+'。按主档长宽高顺序比对，可能影响适配判断，需实测确认。',['P','L'],'high')
    add('内容完整性',f"标题 {checks['title_chars']} 字符，卖点 {checks['points']}/5；关键词"+
        ('与品类词有交集，仍需核实搜索意图' if checks['related'] else '缺失或与品类词无交集，可能影响相关性'),['L','P'])
    if checks['verify_claims'] or checks['material_conflict']:
        add('规格冲突或承诺待查','现有材质、单位或性能表述需凭证，未核清前不沿用，以免误导买家。',['L','P'],'high')
    for gap in missing:
        add('资料缺口',gap+'；无法支持相应卖点。',['P'],'high')
    if 'feedback' in evidence:
        f=evidence['feedback']
        themes='、'.join(f'{k} {n} 条' for k,n in f['themes'].items() if n)
        add('购买误解线索',f"尺寸相关退货 {f['size_returns']} 条、尺寸低星评价 {f['size_low_reviews']} 条；其他低星主题：{themes or '无命中'}。仅授权范围关键词命中，可能重叠或误判，不等于独立买家数。",['feedback','P'])
    if 'search' in evidence:
        terms=evidence['search']
        add('搜索意图',('；'.join(f"{r['term']}：{r['clicks']} 点击 / {r['orders']} 单" for r in terms) or '暂无搜索词')+'。无日期快照，高点击不代表高转化，词义不符不采纳。',['search','P'])
    if 'peers' in evidence:
        detail=[]
        for p in evidence['peers']:
            detail.append(f"{p['day']} {'过期' if p['stale'] else ''} {p['currency']} {p['price']}，较主档价差 {p['peer_minus_catalog'] or '不可比'}，评分 {p['rating'] or '未知'}，标称 {p['claimed_size'] or '尺寸未知'}")
        add('竞品差异',('；'.join(detail) or '暂无快照')+'。仅对照信息披露，不据此宣称我方更优或复制参数。',['peers','P'])
    if 'sales' in evidence:
        add('销量背景','；'.join(f"{r['start']} 起7日 {r['units'] or '未知'} 件，有单 {r['observed_days']} 天" for r in evidence['sales'])+'。缺日不补零，不能归因于文案。',['sales'],'info')
    reasons={'title':'按站点突出主档品类和已核实材质','bullet_points':'分列规格与选购提示，避免将包装当产品','keywords':'仅保留主档支持的本地品类及属性词'}
    by_field={k:['L','P'] for k in changes}
    if 'feedback' in refs:
        by_field['bullet_points'].append('feedback')
        reasons['bullet_points']+='；授权反馈命中尺寸主题，优先消除适配误解'
    if 'search' in refs:
        by_field['keywords'].append('search')
        reasons['keywords']+='；对照实际搜索意图，排除未获主档支持的词'
    reasons['title']+=f"；{t['market']} 站原题 {checks['title_chars']} 字符，"+('标明实测尺寸' if facts['product'] else '不使用包装尺寸')
    risks={'title':'实测变化后需重算尺寸' if facts['product'] else '尺寸缺证，不宣称适配',
           'bullet_points':'不沿用未经核验的性能、认证或承诺','keywords':'无平台排名与转化保障'}
    report=dict(target=t,options=options,changes=changes,reasons=reasons,refs=refs,field_refs=by_field,risks=risks,signals=digest(evidence),
                tools=[k for k in allowed if k in evidence],links=[m for m in ['sales','ads','rma'] if user.can_access_module(m)])
    step('verify','完成范围、字段及证据复核；总耗时',start)
    return AIScenarioResponse(scenario='listing_optimization',agent_id='Agent 03',owner='catalog',listing_analysis=report,
        summary=f"【演示数据】{t['store']} · {t['sku_code']} · {t['asin']} · {t['msku']} · {t['version_label']}。"+('；'.join(missing) or '产品尺寸已记录，写入前需人工复核'),
        findings=findings,missing_items=missing,limitations=notes,confidence=.45 if missing or final['model'].startswith('deterministic') else .72,
        recommendations=[dict(action=k+'：'+v,rationale=reasons[k],evidence_ids=by_field[k],requires_approval=True) for k,v in changes.items()],
        evidence=[dict(evidence_id=k,source_type='domain_tool',source_id='catalog.'+k,metric=k,value=v) for k,v in evidence.items()],
        data_as_of=str(date.today()),graph_trace=trace,model_used=final['model'],requires_approval=True)
