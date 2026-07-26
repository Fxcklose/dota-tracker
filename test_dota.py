from dota import app
import pytest
import random
import string

def random_nickname():
    suffix = ''.join(random.choices(string.ascii_letters + string.digits, k=8))
    return f"test_{suffix}"

@pytest.fixture
def register_user():
    nickname = random_nickname()
    client = app.test_client()
    response = client.post('/auth/register', json ={
        'nickname': nickname,
        'password': '1443123'
    })
    return {'nickname': nickname, 'token': response.json['token']}


def test_users():
    client = app.test_client()
    response = client.get('/users')

    assert response.status_code == 200
    data = response.json
    assert isinstance(data, list)


def test_create_and_delete_match(register_user):
    client = app.test_client()
    headers = {'Authorization': f'Bearer {register_user["token"]}'}

    create_response = client.post('/add/matches',
        json={
            'nickname': register_user['nickname'],
            'hero': 'test',
            'time': 20,
            'result': 'Win',
            'point': 25
        },
        headers=headers
    )
    assert create_response.status_code == 200

    # находим id только что созданного матча
    matches_response = client.get(f'/matches/{register_user["nickname"]}')
    assert matches_response.status_code == 200
    matches = matches_response.json
    match_id = matches[0]['id']   # у нового пользователя это единственный матч

    # удаляем именно его
    delete_response = client.delete(
        f'/users/{register_user["nickname"]}/{match_id}',
        headers=headers
    )
    assert delete_response.status_code == 200