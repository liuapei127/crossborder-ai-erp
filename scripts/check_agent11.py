"""Run against Agent 11 local demo only. --confirm creates one PM case."""
import sys
from playwright.sync_api import sync_playwright, expect
from agent_response import agent_result

with sync_playwright() as pw:
    browser=pw.chromium.launch(channel='msedge')
    for w in (1440,390):
        p=browser.new_page(viewport=dict(width=w,height=950))
        errors=[]
        p.on('pageerror',lambda e:errors.append(str(e)))
        p.on('console',lambda m:errors.append(m.text[:120]) if m.type=='error' else None)
        p.on('dialog',lambda d:d.accept())
        p.set_default_timeout(15000)
        p.goto('http://127.0.0.1:5211')
        summary=p.locator('[aria-label="经营晨报"]')
        area=p.get_by_role('dialog',name='Agent 11 · 经营晨报')
        def nav(label):
            p.locator('button[title="'+label+'"]').first.evaluate('el=>el.click()')
            if label == 'AI 工作台':
                p.get_by_role('button',name='智能助手与跨模块协作',exact=True).click()
        def generate(sid,sku):
            if not area.get_by_label('晨报店铺').is_visible():
                (area if area.is_visible() else summary).get_by_role('button',name='筛选与诊断').click()
            area.get_by_label('晨报店铺').fill('store-amz-'+sid)
            area.get_by_label('晨报商品').fill('SKU-'+sku)
            with p.expect_response('**/scenarios/morning_brief',timeout=60000) as r:
                area.get_by_text('生成晨报',exact=True).click()
            assert r.value.ok
            expect(area.get_by_text('全部凭证与调查记录',exact=False)).to_be_visible()
            assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
            print(w,sku,agent_result(r.value)['trace_id'],flush=True)
        def switch(uid):
            p.keyboard.press('Escape')
            p.get_by_label('切换演示岗位').select_option(uid)
            p.wait_for_load_state('networkidle')
            print(w,uid,p.locator('main').inner_text()[:32],flush=True)
        summary.wait_for()
        generate('us','A100')
        area.screenshot(path=f'.git/brief{w}.png')
        area.locator('summary').first.click()
        if w==1440:
            with p.expect_response('**/api/ai/chat',timeout=60000) as chat:
                area.get_by_text('追问最新证据').first.click()
            assert chat.value.ok and chat.value.request.post_data_json['store_id']=='store-amz-us'
            print('chat',agent_result(chat.value)['trace_id'])
            p.reload()
            summary.wait_for()
        else:
            area.get_by_text('打开业务页').first.click()
            expect(area).to_have_count(0)
            nav('经营驾驶舱')
        summary.wait_for()
        summary.get_by_role('button',name='定时与历史').click()
        expect(area.locator('option').filter(has_text='A100').first).to_be_attached()
        history=area.get_by_label('历史晨报')
        history.select_option(value=history.locator('option').filter(has_text='A100').first.get_attribute('value'))
        switch('u-boss')
        generate('us','A100')
        assert not area.get_by_text('确认交办').count()
        switch('u-pm')
        if not summary.count():nav('经营驾驶舱')
        generate('uk','A400')
        area.locator('summary').first.click()
        expect(area.get_by_text('确认交办').first).to_be_visible()
        if w==1440 and '--confirm' in sys.argv:
            with p.expect_response('**/confirm') as res:
                area.get_by_text('确认交办').first.click()
            print('confirm',res.value.status)
            assert res.value.ok
            generate('uk','A400')
            expect(area).to_contain_text('回执')
        switch('u-warehouse')
        expect(area).to_have_count(0)
        assert not errors,errors
        p.close()
    browser.close()
