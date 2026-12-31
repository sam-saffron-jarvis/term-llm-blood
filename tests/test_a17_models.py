import json
import sys

from web_fixture import Web


def get_list(web, resource):
    status, headers, body = web.get('/ui/v1/' + resource)
    assert status == 200, (status, body)
    assert headers.get('content-type', '').split(';', 1)[0].strip().lower() == 'application/json', headers
    payload = json.loads(body)
    assert payload['object'] == 'list' and isinstance(payload['data'], list), payload
    return payload['data']


def main():
    with Web(sys.argv[1]) as web:
        models = get_list(web, 'models')
        assert [model['id'] for model in models] == ['tiny'], models
        model = models[0]
        assert model['object'] == 'model' and model['alias'] is False, model
        assert type(model['created']) is int and isinstance(model['owned_by'], str), model

        providers = get_list(web, 'providers')
        defaults = [provider for provider in providers if provider['is_default'] is True]
        assert [provider['name'] for provider in defaults] == ['ollama'], providers
        provider = defaults[0]
        assert provider['type'] == 'ollama' and provider['configured'] is True, provider
        assert provider['default_model'] == 'tiny' and provider['models'] == ['tiny'], provider
        assert isinstance(provider['is_builtin'], bool) and isinstance(provider['service_tier'], str), provider


if __name__ == '__main__':
    main()
