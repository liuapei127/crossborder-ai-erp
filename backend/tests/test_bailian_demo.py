import httpx
import pytest

from app.ai import llm
from app.core.config import Settings


@pytest.fixture
def demo(monkeypatch):
    config = Settings(_env_file=None, model_channel='bailian_demo', app_env='demo',
                      demo_mode=True, database_target='demo', demo_model_key='test-demo',
                      backend_model_key='test-prod', dashscope_api_key='test-old',
                      llm_base_url='https://dashscope.aliyuncs.com/compatible-mode/v1')
    monkeypatch.setattr(llm, 'settings', config)
    return config


@pytest.mark.parametrize('field,value', [
    ('model_channel', 'off'), ('model_channel', 'bailian'), ('app_env', 'production'),
    ('demo_mode', False), ('database_target', 'configured'), ('demo_model_key', ''),
    ('demo_model_key', 'test-old'), ('demo_model_key', 'test-prod'), ('demo_model_key', 'sk-sp-test'),
    ('llm_base_url', 'https://coding.dashscope.aliyuncs.com/v1'),
    ('llm_base_url', 'https://example.org/v1')])
def test_isolation(demo, field, value):
    setattr(demo, field, value)
    assert not demo.qwen_enabled
    assert llm.get_qwen_chat_model() is None


def test_demo_transport(demo, monkeypatch):
    assert demo.qwen_enabled and demo.channel_status == 'bailian_demo'
    assert llm.get_qwen_embeddings() is None
    assert 'test-demo' not in repr(demo)

    def reply(client, request, **kwargs):
        assert str(request.url) == demo.llm_base_url + '/chat/completions'
        assert request.headers['Authorization'] == 'Bearer test-demo'
        return httpx.Response(200, request=request, json=dict(
            id='demo', created=1, model=demo.llm_model, object='chat.completion',
            choices=[dict(index=0, finish_reason='tool_calls', message=dict(
                role='assistant', content=None, tool_calls=[dict(id='t1', type='function',
                function=dict(name='stock', arguments='{}'))]))]))

    monkeypatch.setattr(httpx.Client, 'send', reply)
    for fast in (False, True):
        model = llm.get_qwen_chat_model(fast=fast)
        assert model.model_name == (demo.llm_fast_model if fast else demo.llm_model)
        answer = model.bind_tools([dict(name='stock', description='stock', parameters={'type':'object','properties':{}})]).invoke('stock')
        assert answer.tool_calls[0]['name'] == 'stock'
