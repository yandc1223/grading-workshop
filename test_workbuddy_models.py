"""Exercise the real embedded model catalog and activation without contacting WorkBuddy."""
import asyncio
import json
import os
import tempfile
import time
from unittest.mock import AsyncMock, patch

import httpx


async def run():
    from app import main
    from app.hub_flow import HubSession

    hub = main.EMBEDDED.app.state.hub
    store = hub.store
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                 base_url='http://127.0.0.1') as client:
        route = '/api/hub/model-choice'
        assert not (await client.get(route)).json()['authorized']
        assert (await client.post(route, json={'model': 'vision-a'})).status_code == 409

        account = await store.aexecute(
            'INSERT INTO accounts(provider,uid,name,credential,created) VALUES(?,?,?,?,?)',
            ('workbuddy', 'synthetic', 'Synthetic account', 'unused', time.time()))
        await store.aexecute('INSERT INTO pool_members VALUES(1,?)', (account,))
        for model, vision in [('auto', True), ('vision-a', True), ('vision-b', True),
                              ('not-granted', True), ('text-only', False)]:
            await store.aexecute('INSERT INTO models VALUES(?,?,?,NULL)',
                                 (account, model, json.dumps({'vision': vision})))
        async with HubSession(main.EMBEDDED.app, main.EMBEDDED.admin_password()) as session:
            key = await session.create_key('Synthetic key', ['auto', 'vision-a', 'vision-b', 'text-only'])

        # The previous app version stored its credential only in the model/profile.
        legacy = {**main.load_settings()['model'], 'base_url': 'http://127.0.0.1:9/embedded/v1',
                  'model': 'auto', 'api_key': key, 'concurrency': 8}
        other = {'id': 'other', 'name': 'Local model', 'model': main.load_settings()['model']}
        main.save_settings({'model': legacy, 'active_model_profile': 'old',
                            'model_profiles': [other, {'id': 'old', 'name': 'auto', 'model': legacy}]})
        expected = ['auto', 'vision-a', 'vision-b']
        assert (await client.get(route)).json() == {'authorized': True, 'models': expected, 'active': 'auto'}
        for forbidden in ['not-granted', 'text-only', 'unknown', None]:
            assert (await client.post(route, json={'model': forbidden})).status_code == 422
            assert main.load_settings()['model'] == legacy

        for model in ['vision-b', 'vision-a']:
            response = await client.post(route, json={'model': model})
            assert response.status_code == 200, response.status_code
            active = main.load_settings()
            assert active['model']['model'] == main.ModelClient().model == model
            assert active['model']['concurrency'] == 8 and active['model']['api_key'] == key
            assert active['model']['base_url'] == f'http://{main.HOST_FOR_CLIENT}/embedded/v1'
            assert active['model_profiles'][0] == other
            assert active['model_profiles'][1] == {'id': 'old', 'name': '', 'model': active['model']}
            assert (await client.get(route)).json()['active'] == model

        assert (await store.aone('SELECT COUNT(*) AS n FROM api_keys'))['n'] == 1
        # Switching away does not discard the existing WorkBuddy access.
        main.save_settings({'model': other['model'], 'active_model_profile': other['id']})
        assert (await client.get(route)).json()['active'] == ''
        assert (await client.post(route, json={'model': 'vision-b'})).status_code == 200
        assert [p['id'] for p in main.load_settings()['model_profiles']] == ['other', 'old']

        # Simulate a finished scan; only the actual mobile authorization is mocked.
        with patch.object(HubSession, 'poll_oauth', new=AsyncMock(return_value={'done': True})):
            response = await client.post('/api/hub/oauth/poll', json={'login_id': 'synthetic'})
        assert response.status_code == 200, response.status_code
        authorized = response.json()
        assert authorized['model'] != 'auto'
        picked = await client.post(route, json={'model': 'vision-a'})
        assert picked.status_code == 200 and picked.json()['model']['model'] == 'vision-a'
        assert (await store.aone('SELECT COUNT(*) AS n FROM api_keys'))['n'] == 2
        await store.aexecute('UPDATE api_keys SET enabled=0')
        assert (await client.get(route)).status_code == 502
        assert main.load_settings()['model']['model'] == 'vision-a'
    print('PASS: existing authorization, model scope, persistent switch, and simulated QR completion')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        os.environ['GRADER_DATA_DIR'] = data
        asyncio.run(run())
