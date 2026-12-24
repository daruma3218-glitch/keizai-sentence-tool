"""Web references are optional during batch creation and additive during review."""
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import sys

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import generator
import material_store as store
import material_web_photo as web
import pipeline
import web_searcher
from test_materials import choose, make_job, studio
from test_russia_materials import post


@pytest.mark.parametrize('channel,checked,count,enabled', [
    ('roshia', False, 45, False), ('roshia', True, 45, True),
    ('roshia', True, 0, False), ('keizai', False, 45, True),
])
def test_batch_setting_is_saved_and_reused(studio, monkeypatch, channel, checked, count, enabled):
    client, _, root = studio
    monkeypatch.setenv(channel.upper() + '_OPENAI_API_KEY', 'offline')
    monkeypatch.setenv(channel.upper() + '_GEMINI_API_KEY', 'offline')
    launched = []
    project = store.create_project(root, 'russia' if channel == 'roshia' else 'economy',
                                   '試験用の回', {'provider':'gpt-image'})
    monkeypatch.setattr(app, 'threading', SimpleNamespace(Thread=lambda **kw: SimpleNamespace(start=lambda: launched.append(kw))))
    body = {'channel_id':channel, 'project_id':project['project_id'], 'provider':'gpt-image',
            'manuscript_text':'一括生成はテスト用の設定を保存するだけです。'*10,
            'web_image_count':str(count), 'max_diagrams':'125'}
    if checked:
        body['auto_web_photos'] = 'on'
    response = client.post('/start', data=body)
    assert response.status_code == 200, response.text
    jid = response.json['job_id']
    job = root/'output'/jid
    state = store.read(job/'job.json')
    assert len(launched) == 1 and state['auto_web_photos'] is enabled
    assert state['web_image_count'] == (count if enabled else 0)
    settings = store.read(job/'material_context.json')['generation_settings']
    assert settings['auto_web_photos'] is enabled
    args, error = app._build_resume_args(jid)
    assert not error and args[8] == state['web_image_count']
    assert args[9] == settings['max_diagrams'] == state['max_diagrams'] == 125


@pytest.mark.parametrize('mode', ['auto', 'all_ai'])
def test_off_overrides_primary_media_and_cached_routes(tmp_path, monkeypatch, mode):
    job = tmp_path/'job'
    (job/'images').mkdir(parents=True)
    rows = [{'no':1, 'sentence':'現地の港を紹介します。', 'chapter_title':'港', 'block_text':''}]
    store.save(job/'split_result.json', {'analysis':{'title':'港'},'chapters':[{'title':'港','blocks':[]}],
                                         'rows':rows, 'total_sentences':1})
    store.save(job/'routes.json', {'1':{'route':'web_photo','reason':'優先候補','search_query':'港'}})
    store.save(job/'prompts.json', {'rows':[{**rows[0], 'prompt':'port', 'type':'diagram','allowed_terms':[]}]})
    def unexpected(*a, **k):
        pytest.fail('automatic Web photo request')
    for method in ('run_web_search','run_web_search_for_selections','generate_all_prompts','route_all_sentences','split_manuscript'):
        monkeypatch.setattr(pipeline, method, unexpected)
    monkeypatch.setattr(web_searcher,'select_search_worthy_sentences', unexpected)
    monkeypatch.setattr(pipeline, 'get_anthropic_client', lambda *a: object())
    monkeypatch.setattr(pipeline, 'run_parallel_generation', lambda **kw: [
        dict(index=1, filename='1.png', success=True, type='diagram', prompt='port', error='')])
    pipe = pipeline.SentencePipeline(manuscript_text='港の原稿', output_dir=job, provider='nanobanana',
            gemini_key='dummy', verify_diagrams=False, web_image_count=45, route_mode=mode,
            channel_id='roshia', auto_web_photos=False, resume=True, web_search_profile='primary_media')
    manifest = pipe.run()
    assert store.read(job/'routes.json')['1']['route']=='diagram'
    assert manifest['web_results_count'] == 0 and manifest['web_photo_count'] == 0


def test_manual_web_result_keeps_original_and_exports_its_own_credit(studio, monkeypatch):
    client, headers, root = studio
    job, _, original = make_job(root,channel='russia')
    choose(job,original)
    page = client.get('/materials/jobs/'+job.name)
    assert 'data-type="web_photo"' in page.text
    monkeypatch.setattr(generator, 'run_parallel_generation', lambda **kw: pytest.fail('image AI'))
    calls = []
    def research(*args, **kw):
        calls.append(args[1])
        return '',[{'url':'https://example.org/report','title':'出典ページ'}]
    monkeypatch.setattr(web_searcher,'_claude_research_call',research)
    monkeypatch.setattr(web.subscription_runtime, 'api_switch_status', lambda: {'tools':[]})
    buf = BytesIO()
    Image.linear_gradient('L').resize((160,90)).save(buf,format='JPEG')
    monkeypatch.setattr(web,'_read',lambda url,image=False:buf.getvalue() if image else b'<meta property="og:image" content="https://example.org/test.jpg">')
    for _ in range(2):
        got = post(client,headers,job,original,'web-one','generate',target_type='web_photo')
        assert got.status_code == 200, got.text
    lib=got.json['library']
    selected=lib['candidates']['1'][-1]
    assert len(calls)==1 and len(lib['candidates']['1'])==2
    assert selected['web_source_url']=='https://example.org/report'
    assert selected['parent_id']==original['id'] and selected['route']=='web_photo'
    assert lib['selections']['1']==original['id'] and lib['requests']['web-one']['requested_images']==0
    assert (job/selected['filename']).read_bytes()==buf.getvalue()
    duplicate=post(client,headers,job,original,'web-duplicate','generate',target_type='web_photo')
    assert duplicate.status_code==409 and '見つかりません' in duplicate.json['error']
    choose(job,selected)
    handoff=client.get('/api/material-jobs/'+job.name+'/handoff')
    assert 'https://example.org/report' in handoff.text


def test_site_logo_is_skipped_for_the_next_source(tmp_path, monkeypatch):
    """記事に写真が無いと、代表の画像がサイトのロゴのことがある。写真ではないので、次の出典を見る。"""
    def png(image):
        buf = BytesIO()
        image.save(buf, format='PNG')
        return buf.getvalue()
    logo = Image.new('RGBA', (300,300), (0,0,0,0))
    logo.paste((0,72,135,255), (30,110,120,200))
    portrait = Image.new('L', (200,120), 255)
    portrait.paste(Image.linear_gradient('L').resize((90,120)), (55,0))
    pictures = {'https://example.org/logo.png':png(logo), 'https://example.org/photo.png':png(portrait)}
    pages = {'https://example.org/analysis':'logo', 'https://example.org/archive':'photo'}
    monkeypatch.setattr(web.subscription_runtime, 'api_switch_status', lambda: {'tools':[]})
    monkeypatch.setattr(web, '_read', lambda url,image=False: pictures[url] if image else
                        f'<meta property="og:image" content="https://example.org/{pages[url]}.png">'.encode())
    row = {'no':6, 'sentence':'かつてのレーニンやスターリンを彷彿とさせます。'}
    monkeypatch.setattr(web_searcher, '_claude_research_call', lambda *a,**kw: ('', [{'url':url,'title':name} for url,name in pages.items()]))
    path, info = web.find(row, tmp_path, [])
    assert info['web_source_url'] == 'https://example.org/archive' and path.read_bytes() == pictures['https://example.org/photo.png']
    monkeypatch.setattr(web_searcher, '_claude_research_call', lambda *a,**kw: ('', [{'url':'https://example.org/analysis','title':'分析'}]))
    with pytest.raises(web.PhotoUnavailable, match='見つかりません'):
        web.find(row, tmp_path, [])


def test_no_result_or_paid_switch_preserves_selection(studio, monkeypatch):
    client, headers, root = studio
    job, _, source = make_job(root, channel='russia')
    choose(job,source)
    monkeypatch.setattr(web.subscription_runtime,'api_switch_status',lambda:{'tools':['sentence-web-search']})
    monkeypatch.setattr(web_searcher,'_claude_research_call',lambda *a,**kw:pytest.fail('paid'))
    blocked=post(client,headers,job,source,'paid-block','generate',target_type='web_photo')
    assert blocked.status_code==409 and '従量課金' in blocked.json['error']
    monkeypatch.setattr(web.subscription_runtime,'api_switch_status',lambda:{'tools':[]})
    monkeypatch.setattr(web_searcher,'_claude_research_call',lambda *a,**kw:('',[]))
    failed=post(client,headers,job,source,'no-image','generate',target_type='web_photo')
    assert failed.status_code==409
    lib=store.load_library(job)
    assert lib['selections']['1']==source['id'] and len(lib['candidates']['1'])==1


def test_other_channels_keep_their_search_rules(studio):
    client, headers, root=studio
    job, _, source=make_job(root, channel='economy')
    assert 'data-type="web_photo"' not in client.get('/materials/jobs/'+job.name).text
    assert post(client,headers,job,source,'wrong','generate',target_type='web_photo').status_code==409


def test_lookup_requires_public_https(monkeypatch):
    monkeypatch.setattr(web.socket,'getaddrinfo',lambda *a,**kw:[(None,None,None,None,('127.0.0.1',443))])
    monkeypatch.setattr(web.socket,'create_connection',lambda *a,**kw:pytest.fail('not public'))
    with pytest.raises(ValueError):
        web._read('https://example.org/test')
