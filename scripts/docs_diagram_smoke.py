"""Check documentation diagrams against the frontend with mocked read-only API responses.

Run the frontend first, then: .venv/bin/python scripts/docs_diagram_smoke.py
"""
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
root=Path(__file__).resolve().parents[1]
base=os.environ.get('DOCS_TEST_URL', 'http://127.0.0.1:5173')
docs={p.stem:p.read_text() for p in (root/'docs').glob('*.md') if '```mermaid' in p.read_text()}
docs['invalid']='```mermaid\nthis is invalid\n```\n\n```python\nprint(42)\n```'
with sync_playwright() as p:
    browser=p.chromium.launch()
    page=browser.new_page(viewport={'width':1440,'height':1000})
    page.on('pageerror', lambda e: print('BROWSER ERROR',e,flush=True))
    page.on('console', lambda m: print('CONSOLE',m.text[:200],flush=True) if m.type=='error' else None)
    page.add_init_script("sessionStorage.setItem('setuhaul.session', JSON.stringify({mode:'dev',token:'test',me:{role:'REVIEWER',principal_id:'reviewer'}}))")
    def route(r):
        path=r.request.url.split('/api/')[1]
        if path=='coordinator/docs': data={'docs':[{'key':k,'file':k+'.md','title':k} for k in docs]}
        elif path.startswith('coordinator/docs/'): data={'markdown':docs[path.split('/')[-1]]}
        else: data={'cases':[]}
        r.fulfill(json=data)
    page.route('**/api/**',route)
    for key, source in docs.items():
        print('CHECK',key,flush=True)
        page.goto(base+'/?doc='+key+'#/phases/'+key)
        if key=='invalid':
            expect(page.get_by_text('Unable to display this diagram.')).to_be_visible(timeout=30000)
            expect(page.locator('code.language-python')).to_have_text('print(42)\n')
        else:
            count=source.count('```mermaid')
            expect(page.locator('.doc-diagram svg')).to_have_count(count,timeout=60000)
            assert page.get_by_text('Unable to display this diagram.').count()==0
            if key=='architecture':
                page.set_viewport_size({'width':390,'height':844})
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                page.set_viewport_size({'width':1440,'height':1000})
        print('PASS',key,flush=True)
    browser.close()
