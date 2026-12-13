import pytest

from telephony_voice_simulator import personas
from telephony_voice_simulator.integrations import elevenlabs
from telephony_voice_simulator.service.customer import agents as customer_agents


class FakeAgents:
    """ElevenLabs agents and branches in memory: what sync-agent and call routing touch."""

    def __init__(self):
        self.names = {
            personas.base_name('chained'): 'agent_chained',
            personas.base_name('realtime'): 'agent_realtime',
        }
        self.created = []
        self.branches = {}
        self.updates = []
        self.voice = 'voice_base'

    def update_agent(self, agent_id, body, enable_versioning=False):
        self.updates.append((agent_id, body, enable_versioning))
        return {'version_id': f'ver_main_{len(self.updates)}'}

    def find_branch(self, agent_id, _name):
        return self.branches.get(agent_id)

    def create_branch(self, agent_id, _name, _parent_version_id, _description):
        self.branches[agent_id] = f'branch_{agent_id}'

    def find_agent(self, name):
        return self.names.get(name)

    def create_agent(self, name, body):
        self.created.append((name, body))
        self.names[name] = f'agent_created_{len(self.created)}'
        return self.names[name]

    def duplicate_agent(self, _agent_id, name):
        self.names[name] = f'agent_variant_{len(self.names) + 1}'
        return self.names[name]

    def get_agent(self, _agent_id):
        return {'conversation_config': {'tts': {'voice_id': self.voice}}}


@pytest.fixture
def fake_agents(monkeypatch, tmp_path):
    agents = FakeAgents()
    monkeypatch.setattr(customer_agents, 'DATA_DIR', tmp_path / 'data')
    for name in ('update_agent', 'find_branch', 'create_branch', 'find_agent',
                 'create_agent', 'duplicate_agent', 'get_agent'):
        monkeypatch.setattr(elevenlabs, name, getattr(agents, name))
    monkeypatch.setattr(elevenlabs, 'rebase_branch', lambda *_a: {})
    monkeypatch.setattr(elevenlabs, 'branch_version', lambda a, b: f'ver_{b}')
    monkeypatch.setattr(customer_agents, '_BASE_AGENTS', {})
    monkeypatch.setattr(customer_agents, '_VARIANT_AGENTS', {})
    monkeypatch.setattr(customer_agents, '_PINNED_BRANCHES', {})
    return agents


class _MockTwilioHttp:
    """Sends the Twilio SDK's requests to an ``httpx.MockTransport`` handler."""

    is_async = False
    timeout = None

    def __init__(self, handler):
        import httpx

        self._client = httpx.Client(transport=httpx.MockTransport(handler))

    def request(self, method, url, params=None, data=None, headers=None, auth=None,
                timeout=None, allow_redirects=False):
        from twilio.http.response import Response

        r = self._client.request(method, url, params=params, data=data, headers=headers)
        return Response(r.status_code, r.text, r.headers)


@pytest.fixture()
def twilio_sdk():
    """Builds a real Twilio SDK client whose HTTP goes to an httpx handler."""
    from twilio.rest import Client

    def build(handler, account='AC1'):
        return Client(account, 'token', http_client=_MockTwilioHttp(handler), environment={})

    return build


class _MockAsyncTwilioHttp(_MockTwilioHttp):
    is_async = True

    async def request(self, *args, **kwargs):
        return super().request(*args, **kwargs)

    async def close(self):
        return None


@pytest.fixture()
def elevenlabs_sdk(monkeypatch):
    """Route ``elevenlabs.sdk_client`` to a real SDK client over an httpx handler.

    Returns the requests seen.
    """
    from contextlib import contextmanager

    import httpx
    from elevenlabs.client import ElevenLabs

    seen = []

    def install(handler):
        def recorded(request):
            seen.append(request)
            return handler(request)

        @contextmanager
        def build(key, *, timeout):
            with httpx.Client(transport=httpx.MockTransport(recorded)) as http:
                yield ElevenLabs(api_key=key, httpx_client=http)

        monkeypatch.setattr(elevenlabs, 'sdk_client', build)
        return seen

    return install
