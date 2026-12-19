"""Public installation guidance exposes only fixed canonical readiness codes."""
from types import SimpleNamespace
import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize('code', ['local_guard_unavailable', 'local_guard_configuration_invalid'])
async def test_installer_receives_only_actual_active_guard_hold_code(monkeypatch, code):
    from routes import ai
    async def observed():
        return {'providers': [
            {'id': 'other', 'model': 'other', 'active': False, 'available': False,
             'architecture_acknowledged': False, 'readiness_code': 'private-path=/secret/key'},
            {'id': 'local', 'model': 'jeeves', 'active': True, 'available': False,
             'architecture_acknowledged': False, 'readiness_code': code}],
            'active': 'local', 'available': False}
    monkeypatch.setattr(ai.EngineClient, 'from_env', classmethod(lambda cls: SimpleNamespace(provider_status=observed)))
    result = await ai.get_ai_providers()
    assert result['active_readiness_code'] == code
    assert result['providers'][1]['readiness_code'] == code
    assert 'readiness_code' not in result['providers'][0]
    assert result['llm_available'] is False and result['availability_observed'] is True
    assert '/secret/' not in str(result)


@pytest.mark.asyncio
async def test_untrusted_error_text_and_inactive_hold_do_not_become_active_install_guidance(monkeypatch):
    from routes import ai
    async def observed():
        return {'providers': [
            {'id': 'local', 'model': 'jeeves', 'active': True, 'available': False,
             'architecture_acknowledged': False, 'readiness_code': '/private/model/key.pem'},
            {'id': 'other', 'model': 'other', 'active': False, 'available': False,
             'architecture_acknowledged': False, 'readiness_code': 'local_guard_unavailable'}],
            'active': 'local', 'available': False}
    monkeypatch.setattr(ai.EngineClient, 'from_env', classmethod(lambda cls: SimpleNamespace(provider_status=observed)))
    result = await ai.get_ai_providers()
    assert 'active_readiness_code' not in result
    assert 'readiness_code' not in result['providers'][0]
    assert '/private/' not in str(result)
