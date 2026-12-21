"""Read-only Edge smoke; run against the isolated Agent03 demo."""
from pathlib import Path
import os
from playwright.sync_api import sync_playwright, expect
from agent_response import agent_result

OUT=Path('../agent03-edge-v2')
OUT.mkdir(exist_ok=True)


def check(browser,width):
    p=browser.new_page(viewport={'width':1440,'height':940})
    errors=[]
    traces=[]
    p.on('pageerror',lambda e:errors.append(str(e)))
    p.on('console',lambda m:errors.append(m.text) if m.type=='error' else None)
    p.goto(os.getenv('AGENT03_URL','http://127.0.0.1:5303'))
    def visit(name):
        p.set_viewport_size({'width':1440,'height':940})
        p.locator('nav[aria-label="主模块导航"]').get_by_role('button',name=name,exact=True).click()
        p.set_viewport_size({'width':width,'height':940})
    def run(button,tag):
        with p.expect_response('**/api/ai/scenarios/listing_optimization',timeout=55000) as response:
            button.click()
        data=agent_result(response.value)
        print(tag,width,data.get('trace_id'),data.get('model_used'),data.get('limitations'),flush=True)
        assert data['model_used'].startswith('qwen:')
        assert data['listing_analysis']['field_refs']['title']==['L','P']
        expect(p.locator('body')).to_contain_text(data['trace_id'])
        p.screenshot(path=OUT/f'{tag}-{width}.png')
        assert p.evaluate('document.documentElement.scrollWidth<=innerWidth') and not errors,errors
        if tag!='restricted':
            traces.append(data['trace_id'])
    try:
        visit('商品中心')
        p.get_by_text('多站点Listing与文案',exact=False).first.click(timeout=8000)
        p.get_by_role('button',name='诊断与版本').first.click(timeout=8000)
        run(p.get_by_role('button',name='诊断与改写'),'catalog')
        expect(p.get_by_role('button',name='保存待复核版本')).to_be_disabled()
        p.keyboard.press('Escape')
        visit('AI 工作台')
        card=p.locator('#scenario-listing_optimization')
        run(card.locator('button[aria-label^="运行"]'),'workbench')
        log=p.request.get(os.getenv('AGENT03_API','http://127.0.0.1:8203')+'/api/ai/traces?limit=100',headers={'X-Demo-User':'u-admin'})
        assert set(traces)<={r['trace_id'] for r in log.json()['items']}
        p.set_viewport_size({'width':1440,'height':940})
        p.get_by_label('切换演示岗位').select_option('u-us-ads')
        expect(p.get_by_label('切换演示岗位')).to_have_value('u-us-ads')
        visit('商品中心')
        p.get_by_role('button',name='诊断与版本').first.click(timeout=8000)
        run(p.get_by_role('button',name='诊断与改写'),'restricted')
        expect(p.get_by_role('button',name='保存待复核版本')).to_have_count(0)
    except Exception:
        print(errors,p.locator('body').inner_text()[:400])
        p.screenshot(path=OUT/'error.png')
        raise
    finally:
        p.close()


if __name__=='__main__':
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel='msedge')
        for width in [1440,390]:
            check(browser,width)
