import psycopg2
import psycopg2.extras
from psycopg2 import pool
from flask import Flask, jsonify,request, send_file
import jwt
from datetime import datetime, timedelta, timezone
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
import websockets
import threading
import asyncio
import json
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
import io
import os
from dotenv import load_dotenv

load_dotenv()

SECRET = os.environ.get('JWT_SECRET')
clients = []

app = Flask(__name__)

#Подгрузка HTML страницы
with open('index.html', 'r', encoding='utf-8') as f:
    HTML_TEMPLATE = f.read()

@app.route('/')
def index():
    return HTML_TEMPLATE

#Пулы для снижения нагрузок при подключении к базе данных
connection_pool = pool.SimpleConnectionPool(
    1,
    20, 
    host = os.environ.get('DB_HOST'),
    database = os.environ.get('DB_NAME'),
    user = os.environ.get('DB_USER'),
    password = os.environ.get('DB_PASSWORD')
)


#Вспомогательные функции вызывающие коннект из пула и возвращающие его обратно
def get_db():
    return connection_pool.getconn()

def release_db(conn):
    connection_pool.putconn(conn)

#Проверка на наличие токена
def require_token(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get('Authorization')
        
        if not token:
            return jsonify({'error': 'токен не передан'}), 401
        
        try:
            token = token.split(' ')[1]
            data = jwt.decode(token, SECRET, algorithms=['HS256'])
            request.user = data['user']  
        except jwt.ExpiredSignatureError:
            return jsonify({'error': 'токен истёк'}), 401
        except Exception:
            return jsonify({'error': 'токен неверный'}), 401
        
        return f(*args, **kwargs)
    return decorated

#проверка на тренера
def require_trener(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        conn = get_db()
        try:
            cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cursor.execute('SELECT role FROM users WHERE nickname = %s', (request.user,))
            row = cursor.fetchone()
 
            if not row:
                return {'error': 'User not found'}, 404
 
            if row['role'] != 'trener':
                return {'error': 'Only trainers can do this'}, 403
 
            return f(*args, **kwargs)
        finally:
            release_db(conn)
    return decorated

#логирование
def log_event(user_id, event_type, details=''):
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO event_logs (user_id, event_type, details)
            VALUES (%s, %s, %s)
        ''', (user_id, event_type, details))
        conn.commit()
    except Exception:
        conn.rollback()  # логирование никогда не должно ломать основной функционал
    finally:
        release_db(conn)

#Все пользователи
@app.route('/users')
def all_users():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('SELECT * FROM users')
        rows = cursor.fetchall()
        return jsonify(rows)
    finally:
        release_db(conn)  # выполнится ВСЕГДА, даже при ошибке

#Все матчи
@app.route('/matches')
def all_matches():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('SELECT * FROM matches')
        rows = cursor.fetchall()
        return jsonify(rows)
    finally:
        release_db(conn)

#Вся инфа про одного пользователя
@app.route('/users/<string:nickname>')
def one_user(nickname):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('SELECT * FROM users WHERE nickname = %s', (nickname,))
        result = cursor.fetchall()
        return jsonify(result)
    finally:
        release_db(conn)
 
#Матч по nickname пользователя
@app.route('/matches/<string:nickname>')
def macth_nickname_user(nickname):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('''
        SELECT matches.* 
        FROM matches
        JOIN users ON matches.user_id = users.id
        WHERE users.nickname = %s
        ''', (nickname,))
        matches = cursor.fetchall()
        return jsonify(matches)
    finally:
        release_db(conn)

#Обновка ммр при удалении матча
@app.route('/users/<string:nickname>/<int:id>', methods = ['DELETE'])
@require_token
def update_mmr(nickname, id):

    if request.user != nickname:
        return {'error': 'Not authorized'}, 403
    
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute('''
        SELECT matches.result, matches.point
        FROM matches
        JOIN users ON matches.user_id = users.id
        WHERE users.nickname = %s AND matches.id = %s
        ''', (nickname, id))
        point = cursor.fetchone()
        point_value = int(point[1])

        cursor.execute('SELECT mmr FROM users WHERE nickname = %s', (nickname,))
        mmr = cursor.fetchone()

        if point[0] == 'Win':
            new_mmr = mmr[0] + point_value
            cursor.execute('UPDATE users SET mmr = %s WHERE nickname = %s' , (new_mmr,nickname))
        elif point[0] == 'Lose':
            new_mmr = mmr[0] - point_value
            cursor.execute('UPDATE users SET mmr = %s WHERE nickname = %s' , (new_mmr,nickname))    
        cursor.execute('DELETE FROM matches WHERE id = %s', (id,))
        conn.commit()
        return {'status':'updated'}
    except Exception as e:
        print(f"ОШИБКА: {e}")
        conn.rollback()
        return {'error':str(e)},500
    finally:
        release_db(conn)

#Матчи по героям
@app.route('/matches/hero/<string:hero>')
def match_hero(hero):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('SELECT * FROM matches WHERE hero = %s', (hero,))
        matches = cursor.fetchall()
    
        if not matches:
            return {'error': 'Hero not found'}, 404
        return jsonify(matches)
    finally:
        release_db(conn)

#Сортировка юзеров по ммр
@app.route('/users/sortmmr')
def sort_mmr():
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM users ORDER BY mmr ASC')
        mmr = cursor.fetchall()
        return jsonify(mmr)
    finally:
        release_db(conn)

#Добавить матч
@app.route('/add/matches', methods=['POST'])
@require_token
def add_match():
    nickname = request.json.get('nickname')
    hero = request.json.get('hero')
    time = request.json.get('time')
    result = request.json.get('result')
    point = request.json.get('point')
    
    if point is None or point < 0:
        return {'error': 'Очки не могут быть отрицательными'}, 400
    
    if time is not None and time < 0:
        return {'error': 'Время не может быть отрицательным'}, 400
    
    conn = get_db()
    cursor = conn.cursor()
    if request.user == nickname:
        try:
            cursor.execute('SELECT id FROM users WHERE nickname = %s', (nickname,))
            user_id = cursor.fetchone()
            
            if not user_id:
                return {'error': 'Player not found'}, 404
            
            # Находим hero_id по имени (если герой есть в таблице heroes)
            cursor.execute('SELECT id FROM heroes WHERE name = %s AND is_active = TRUE', (hero,))
            hero_row = cursor.fetchone()
            hero_id = hero_row[0] if hero_row else None
            
            cursor.execute(
                'INSERT INTO matches (user_id, hero, hero_id, time, result, point) VALUES (%s, %s, %s, %s, %s, %s)',
                (user_id[0], hero, hero_id, time, result, point)
            )
            conn.commit()
            return jsonify({'status': 'Ok'})
        except Exception as e:
            return {'error': str(e)}, 500
        finally:
            release_db(conn)
    else:
        return {'error': 'Not validated user'}, 403

#регистрация
@app.route('/auth/register', methods=['POST'])
def register():
    nickname = request.json.get('nickname')
    password = request.json.get('password')
    mmr = request.json.get('mmr', 0)  # дефолтный mmr если не передан

    conn = get_db()
    cursor = conn.cursor()
    try:
        hashed = generate_password_hash(password)
        
        cursor.execute(
            'INSERT INTO users (nickname, mmr) VALUES (%s, %s) RETURNING id',
            (nickname, mmr)
        )
        user_id = cursor.fetchone()[0]
        
        cursor.execute(
            'INSERT INTO auth (nickname, password, user_id) VALUES (%s, %s, %s)',
            (nickname, hashed, user_id)
        )
        
        conn.commit()
        log_event(user_id, 'register', f'Зарегистрирован: {nickname}')

        token = jwt.encode(
            {'user': nickname, 'exp': datetime.now(timezone.utc) + timedelta(hours=1)},
            SECRET, algorithm='HS256'
        )
        return jsonify({'token': token})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 400
    finally:
        release_db(conn)

#авторизация
@app.route('/auth/login', methods = ['POST'])
def login():
    nickname = request.json.get('nickname')
    password = request.json.get('password')

    
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute('SELECT is_banned FROM users WHERE nickname = %s', (nickname,))
    ban_status = cursor.fetchone()
    if ban_status and ban_status[0]:
        return jsonify({'error': 'Ваш аккаунт заблокирован'}), 403
    
    cursor.execute('SELECT password FROM auth WHERE nickname = %s', (nickname,))
    based_password = cursor.fetchone()
    release_db(conn)

    if not based_password:
        return jsonify({'error': 'user not found'}), 404

    if check_password_hash(based_password[0], password):
        token = jwt.encode(
            {'user': nickname, 'exp': datetime.now(timezone.utc) + timedelta(hours=1)},
            SECRET, algorithm='HS256'
        )
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (nickname,))
        uid = cursor.fetchone()
        log_event(uid[0] if uid else None, 'login', f'Вход: {nickname}')
        return jsonify({'token': token})
    else:
        return jsonify({'error': 'wrong password'}), 401

#Поиск юзера  
@app.route('/search/users',methods = ['POST'])
def search_user():
    nickname = request.json.get('nickname')

    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute('SELECT * FROM users WHERE nickname = %s',(nickname,))
        user = cursor.fetchone()
        return jsonify(user)
    finally:
        release_db(conn)




#НОВЫЙ ФУНКЦИОНАЛ
#прикрепить видео к матчу
@app.route('/videos', methods = ['POST'])
@require_token
def add_video():
    nickname = request.json.get('nickname')
    match_id = request.json.get('match_id')
    title = request.json.get('title')
    url = request.json.get('url')
    description = request.json.get('description')

    conn = get_db()
    cursor = conn.cursor()
    if request.user == nickname:
        try:
            cursor.execute('SELECT id FROM users WHERE nickname = %s', (nickname,))
            id = cursor.fetchone()

            if not id:
                return {'error':'Player not found'}, 404
            
            cursor.execute('INSERT INTO videos (user_id,match_id,title,url,description) VALUES (%s,%s,%s,%s,%s)', (id[0],match_id,title,url,description))
            conn.commit()
            return jsonify({'status':'Ok'})
        except Exception as e:
            return {'error':str(e)},500
        finally:
            release_db(conn)
    else:
        return {'error':'Not vailidate user'}, 403
    
#Видео привязанные к матчу
@app.route('/matches/<int:match_id>/videos')
def matches_video(match_id):
    conn = get_db()
    cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cursor.execute('SELECT id, title, url, description FROM videos WHERE match_id = %s', (match_id,))
        videos = cursor.fetchall()
        return jsonify(videos)
    finally:
        release_db(conn)

#Удаление видео
@app.route('/videos/<int:video_id>', methods = ['DELETE'])
@require_token
def delete_video(video_id):
    conn = get_db()
    cursor = conn.cursor()

    try:
        cursor.execute('''SELECT nickname
                       FROM users
                       JOIN videos ON users.id = videos.user_id
                       WHERE videos.id = %s''', (video_id,))
        owner = cursor.fetchone()

        if not owner:
            return {'error': 'Video not found'}, 404
        
        if request.user != owner[0]:
            return {'error': 'Not authorized'}, 403
        

        cursor.execute('DELETE FROM videos WHERE id = %s', (video_id,))
        conn.commit()
        return jsonify({'status': 'Ok'})
    finally:
        release_db(conn)





#Удаление комментария
@app.route('/comments/<int:comment_id>', methods = ['DELETE'])
@require_token
def delete_comments(comment_id):
    conn = get_db()
    cursor = conn.cursor()

    try:
        cursor.execute('''SELECT nickname
                       FROM users
                       JOIN comments ON users.id = comments.user_id
                       WHERE comments.id = %s''', (comment_id,))
        owner = cursor.fetchone()

        if not owner:
            return {'error': 'Video not found'}, 404
        
        if request.user != owner[0]:
            return {'error': 'Not authorized'}, 403
        
        cursor.execute('DELETE FROM comments WHERE id = %s', (comment_id,))
        conn.commit()
        return jsonify({'status': 'Ok'})
    finally:
        release_db(conn)

#Все комментарии к матчу
@app.route('/matches/<int:match_id>/comments')
def all_comment_matches(match_id):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('''
            SELECT comments.id, comments.text, users.nickname AS author
            FROM comments
            JOIN users ON comments.user_id = users.id
            WHERE match_id = %s
        ''', (match_id,))
        matches = cursor.fetchall()
        return jsonify(matches)
    finally:
        release_db(conn)

#добавление коммента к матчу
@app.route('/matches/<int:match_id>/comments', methods = ['POST'])
@require_token
def add_comment(match_id):
    conn = get_db()
    cursor = conn.cursor()

    try:
        text = request.json.get('text')

        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        user_id= cursor.fetchone()

        if not user_id:
            return {'error': 'User not found'}, 404
        
        cursor.execute('INSERT INTO comments (user_id,match_id,text) VALUES (%s,%s,%s) RETURNING id', (user_id[0],match_id,text))
        last = cursor.fetchone()[0]
        conn.commit()
        return jsonify({'id': last, 'status': 'ok'})
    except Exception as e:
        conn.rollback()
        return {'error':str(e)},500
    finally:
        release_db(conn)




#Все друзья
@app.route('/friends')
@require_token
def all_friends():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        user_row = cursor.fetchone()
        if not user_row:
            return {'error': 'User not found'}, 404
        user_id = user_row['id']
        
        cursor.execute('''
            SELECT 
                f.id,
                f.user_id,
                f.friend_id,
                f.status,
                u.nickname,
                CASE 
                    WHEN f.user_id = %s THEN 'outgoing' 
                    ELSE 'incoming' 
                END as direction
            FROM friends f
            JOIN users u ON (
                (f.user_id = %s AND u.id = f.friend_id) OR 
                (f.friend_id = %s AND u.id = f.user_id)
            )
            WHERE (f.user_id = %s OR f.friend_id = %s)  
                AND u.id != %s
                AND f.status IN ('waiting', 'accepted')
        ''', (user_id, user_id, user_id, user_id, user_id, user_id))
        
        friends = cursor.fetchall()
        
        if not friends:
            return jsonify([])
        
        # Убираем дубликаты (если есть)
        unique_friends = []
        seen = set()
        for f in friends:
            key = (min(f['user_id'], f['friend_id']), max(f['user_id'], f['friend_id']))
            if key not in seen:
                seen.add(key)
                unique_friends.append(f)
        
        return jsonify(unique_friends)
    except Exception as e:
        print(f"Error in all_friends: {e}")
        return jsonify([])
    finally:
        release_db(conn)

#отправить заявку
@app.route('/friends/request', methods=['POST'])
@require_token
def request_friends():
    conn = get_db()
    cursor = conn.cursor()
    try:
        friend_nickname = request.json.get('nickname')

        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        user_result = cursor.fetchone()
        if not user_result:
            return {'error': 'User not found'}, 404
        user_id = user_result[0]

        cursor.execute('SELECT id FROM users WHERE nickname = %s', (friend_nickname,))
        friend_result = cursor.fetchone()
        if not friend_result:
            return {'error': 'Friend not found'}, 404
        friend_id = friend_result[0]

        if user_id == friend_id:
            return {'error': 'You cant add yourself as a friend'}, 400

        
        cursor.execute('''
            SELECT id, status FROM friends 
            WHERE (user_id = %s AND friend_id = %s) 
               OR (user_id = %s AND friend_id = %s)
        ''', (user_id, friend_id, friend_id, user_id))
        
        existing = cursor.fetchone()
        if existing:
            if existing[1] == 'accepted':
                return {'error': 'You are already friends'}, 400
            elif existing[1] == 'waiting':
                return {'error': 'the application has already been sent'}, 400

        cursor.execute(
            'INSERT INTO friends (user_id, friend_id, status) VALUES (%s, %s, %s)',
            (user_id, friend_id, 'waiting')
        )
        
        cursor.execute(
            'INSERT INTO friends (user_id, friend_id, status) VALUES (%s, %s, %s)',
            (friend_id, user_id, 'waiting')
        )

        conn.commit()
        return {'status': 'Ok', 'message': 'application sent'}
        
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)

#Принять друга
@app.route('/friends/<int:friend_id>/accept', methods=['PUT'])
@require_token
def accept_friend(friend_id):
    conn = get_db()
    cursor = conn.cursor()
    try:
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        user_result = cursor.fetchone()
        if not user_result:
            return {'error': 'User not found'}, 404
        user_id = user_result[0]

        cursor.execute(
            'SELECT id FROM friends WHERE user_id = %s AND friend_id = %s AND status = %s',
            (friend_id, user_id, 'waiting')
        )
        friend_request = cursor.fetchone()
        
        if not friend_request:
            return {'error': 'application not found'}, 404

        cursor.execute(
            'UPDATE friends SET status = %s WHERE user_id = %s AND friend_id = %s',
            ('accepted', friend_id, user_id)
        )
        
        cursor.execute(
            'UPDATE friends SET status = %s WHERE user_id = %s AND friend_id = %s',
            ('accepted', user_id, friend_id)
        )
        
        conn.commit()
        return {'status': 'Ok', 'message': 'application accepted'}
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)



#чат
async def handle(websocket):
    clients.append(websocket)
    try:
        async for message in websocket:
            conn = get_db()
            cursor = conn.cursor()

            data = json.loads(message)
            
            cursor.execute('SELECT id FROM users WHERE nickname = %s', (data['author'],))
            user_id = cursor.fetchone()

            if not user_id:
                continue  

            cursor.execute('INSERT INTO chat_messages (user_id,text,reply_to) VALUES (%s,%s,%s) RETURNING id', (user_id[0],data['text'],data.get('reply_to') ))
            id = cursor.fetchone()
            
            conn.commit()

            release_db(conn)
 
            
            response_data = json.dumps({
            'id': id[0],
            'author': data['author'],
            'text': data['text'],
            'reply_to': data.get('reply_to') 
            })

            for client in clients:
                await client.send(response_data)
    except websockets.ConnectionClosed:
        pass
    finally:
        clients.remove(websocket)

#история чата
@app.route('/chat/history')
def chat_history():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('''
            SELECT chat_messages.id, chat_messages.text, chat_messages.reply_to,
                   users.nickname,
                   COUNT(message_likes.id) AS likes_count
            FROM chat_messages
            JOIN users ON chat_messages.user_id = users.id
            LEFT JOIN message_likes ON message_likes.message_id = chat_messages.id
            GROUP BY chat_messages.id, chat_messages.text, chat_messages.reply_to, users.nickname
            ORDER BY chat_messages.created_at ASC
            LIMIT 50
        ''')
        messages = cursor.fetchall()
        return jsonify(messages)
    finally:
        release_db(conn)

#лайкнутые сообщения 
@app.route('/chat/<int:message_id>/like', methods = ['PUT'])
@require_token
def like_message(message_id):
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        id_row = cursor.fetchone()

        if not id_row:
            return {'error': 'User not found'}, 404
        
        id = id_row[0]

        cursor.execute('SELECT id FROM message_likes WHERE message_id = %s AND user_id = %s',(message_id,id))
        existing = cursor.fetchone()

        if existing:
            cursor.execute('DELETE FROM message_likes WHERE message_id = %s AND user_id = %s',(message_id,id))
            conn.commit()
            return jsonify({'liked': False})
        else:
            cursor.execute('INSERT INTO message_likes (message_id,user_id) VALUES (%s,%s)',(message_id,id))
            conn.commit()
            return jsonify({'liked': True})
        
    finally:
        release_db(conn)




#стать тренером
@app.route('/treners/<string:nickname>/start', methods = ['PUT'])
@require_token
def start_tren(nickname):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        if not nickname:
            return {'error':'User not found'}, 404
        
        if request.user == nickname:
            cursor.execute('SELECT mmr, role FROM users WHERE nickname = %s', (nickname,))
            role = cursor.fetchone()

            if not role:
                return {'error': 'User not found'}, 404

            if role['role'] == 'trener':
                return {'error':'You are already trener'}, 400
            
            if role['mmr'] < 12000:
                return {'error':'You have low mmr'}, 400

            cursor.execute('UPDATE users SET role = %s WHERE nickname = %s', ('trener',nickname,))
            conn.commit()
            return {'status':'Ok'}, 200
        else:
            return {'error':'You cant do this'}, 403
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)

#Все тренеры
@app.route('/treners/all')
def all_treners():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('SELECT * FROM users WHERE role = %s', ('trener',))
        treners = cursor.fetchall()

        return jsonify(treners)
    finally:
        release_db(conn)

#Отправить заявку на тренерство 
@app.route('/training/request', methods = ['POST'])
@require_token
def training_request():
    conn = get_db()

    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        cursor.execute('SELECT id, role FROM users WHERE nickname = %s', (request.user,))
        role = cursor.fetchone()

        if not role:
            return {'error':'User not found'}, 404
        
        if role['role'] == 'trener':
            return {'error':'You are trener'}, 404
        
        schedule = request.json.get('schedule_at')
        trener_nickname = request.json.get('trener')
        if not trener_nickname:
            return {'error':'Enter trener nickname'}, 404
        
        cursor.execute('SELECT id,role FROM users WHERE nickname = %s',(trener_nickname,))
        trener_role = cursor.fetchone()

        if not trener_role:
            return {'error':'trener not found'}, 404

        if trener_role['role'] == 'player':
            return {'error':'This is player'}, 404
        
        cursor.execute('SELECT * FROM training_sessions WHERE player_id = %s AND trainer_id = %s AND status = %s', (role['id'],trener_role['id'],'waiting'))
        existing = cursor.fetchone()
        if existing:
            return {'Status':'already have a training'}

        cursor.execute('INSERT INTO training_sessions (player_id,trainer_id,status,scheduled_at) VALUES (%s,%s,%s,%s) RETURNING id,player_id,trainer_id,status,scheduled_at', (role['id'],trener_role['id'],'waiting',schedule))
        last = cursor.fetchone()
        conn.commit()
        return jsonify({'id':last['id'],'player_id':last['player_id'],'trainer_id':last['trainer_id'],'status':last['status'],'schedule_at':last['scheduled_at']})
    finally:
        release_db(conn)

#Запросы игрока
@app.route('/training/my-requests')
@require_token
def player_requests():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        cursor.execute('SELECT id,role FROM users WHERE nickname = %s', (request.user,))
        player_id = cursor.fetchone()

        if not player_id:
            return {'error':'player not found'},404
        
        if player_id['role'] == 'trener':
            return {'error':'You are trener'}, 404
        
        cursor.execute('SELECT * FROM training_sessions WHERE player_id = %s', (player_id['id'],))
        training = cursor.fetchall()

        return jsonify(training)
    finally:
        release_db(conn)

#Запросы для тренера
@app.route('/training/incoming')
@require_token
def training_incoming():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        cursor.execute('SELECT id,role FROM users WHERE nickname = %s', (request.user,))
        player_id = cursor.fetchone()

        if not player_id:
            return {'error':'player not found'},404
        
        if player_id['role'] == 'player':
            return {'error':'You are player'}, 404
        
        cursor.execute('SELECT * FROM training_sessions WHERE trainer_id = %s', (player_id['id'],))
        training = cursor.fetchall()

        return jsonify(training)
    finally:
        release_db(conn)

#Подтверждение тренировки тренером
@app.route('/training/<int:id>/confirm', methods = ['PUT'])
@require_token
def accept_training(id):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        cursor.execute('SELECT role FROM users WHERE nickname = %s', (request.user,))
        role = cursor.fetchone()

        if not role:
            return {'error':'Not found'},404

        if role['role'] == 'player':
            return {'error':'You are player'}, 404
        
        cursor.execute('SELECT trainer_id, status FROM training_sessions WHERE id = %s', (id,))
        session = cursor.fetchone()

        if not session:
            return {'error': 'Not found'}, 404

        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        my_id = cursor.fetchone()

        if session['trainer_id'] != my_id['id']:
            return {'error': 'Not your session'}, 403
        
        cursor.execute('SELECT status FROM training_sessions WHERE id = %s', (id,))
        status = cursor.fetchone()
        if not status:
            return {'error': 'Training not found'}, 404
        if status['status'] == 'confirmed':
            return {'status':'Already confirmed'}, 200
        
        cursor.execute('UPDATE training_sessions SET status = %s WHERE id = %s', ('confirmed', id))
        conn.commit()
        return {'status':'Training confirmed'}
    finally:
        release_db(conn)

#Отмена тренировки
@app.route('/training/<int:id>/cancel', methods = ['PUT'])
@require_token
def cancel_training(id):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        my_id = cursor.fetchone()

        if not my_id:
            return {'error': 'Not found'}, 404

        cursor.execute('SELECT player_id, trainer_id, status FROM training_sessions WHERE id = %s', (id,))
        session = cursor.fetchone()

        if not session:
            return {'error': 'Training not found'}, 404

        if my_id['id'] != session['player_id'] and my_id['id'] != session['trainer_id']:
            return {'error': 'Not your session'}, 403

        if session['status'] == 'canceled':
            return {'status': 'Already canceled'}, 200

        cursor.execute('UPDATE training_sessions SET status = %s WHERE id = %s', ('canceled', id))
        conn.commit()
        return {'status': 'Training canceled'}
    finally:
        release_db(conn)




#удаление сообщений
@app.route('/admin/chat/<int:message_id>', methods=['DELETE'])
@require_token
@require_trener
def admin_delete_chat_message(message_id):
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM chat_messages WHERE id = %s', (message_id,))
        if not cursor.fetchone():
            return {'error': 'Message not found'}, 404
 
        cursor.execute('DELETE FROM chat_messages WHERE id = %s', (message_id,))
        conn.commit()
        log_event(request.user, 'delete_message', f'Удалено сообщение #{message_id}')
        return jsonify({'status': 'deleted'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)

@app.route('/admin/comments/<int:comment_id>', methods=['DELETE'])
@require_token
@require_trener
def admin_delete_comment(comment_id):
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM comments WHERE id = %s', (comment_id,))
        if not cursor.fetchone():
            return {'error': 'Comment not found'}, 404
 
        cursor.execute('DELETE FROM comments WHERE id = %s', (comment_id,))
        conn.commit()
        return jsonify({'status': 'deleted'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)

#предупреждение и блокировка
@app.route('/admin/warnings', methods=['POST'])
@require_token
@require_trener
def issue_warning():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
 
        nickname = request.json.get('nickname')
        reason = request.json.get('reason')
        source_type = request.json.get('source_type')   # 'chat_message' или 'comment'
        source_id = request.json.get('source_id')         # id того что удалили (может быть null)
 
        if not nickname:
            return {'error': 'Укажи nickname нарушителя'}, 400
 
        # находим нарушителя
        cursor.execute('SELECT id, is_banned FROM users WHERE nickname = %s', (nickname,))
        target = cursor.fetchone()
        if not target:
            return {'error': 'User not found'}, 404
 
        if target['is_banned']:
            return {'error': 'Пользователь уже заблокирован'}, 400
 
        # находим id тренера который выдаёт предупреждение
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        trener = cursor.fetchone()
 
        # записываем предупреждение
        cursor.execute('''
            INSERT INTO warnings (user_id, issued_by, reason, source_type, source_id)
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id
        ''', (target['id'], trener['id'], reason, source_type, source_id))
        warning_id = cursor.fetchone()['id']
 
        # считаем СКОЛЬКО всего предупреждений у этого пользователя
        cursor.execute('SELECT COUNT(*) AS cnt FROM warnings WHERE user_id = %s', (target['id'],))
        total_warnings = cursor.fetchone()['cnt']
 
        banned_now = False
        if total_warnings >= 2:
            cursor.execute('UPDATE users SET is_banned = TRUE WHERE id = %s', (target['id'],))
            banned_now = True
 
        conn.commit()
        log_event(trener['id'], 'warning', f'Предупреждение пользователю {nickname}: {reason}')
        return jsonify({
            'status': 'warning issued',
            'warning_id': warning_id,
            'total_warnings': total_warnings,
            'banned': banned_now
        })
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)
 
 
@app.route('/admin/warnings/<string:nickname>')
@require_token
@require_trener
def get_user_warnings(nickname):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
 
        cursor.execute('SELECT id, is_banned FROM users WHERE nickname = %s', (nickname,))
        target = cursor.fetchone()
        if not target:
            return {'error': 'User not found'}, 404
 
        cursor.execute('''
            SELECT warnings.id, warnings.reason, warnings.source_type,
                   warnings.created_at, issuer.nickname AS issued_by
            FROM warnings
            JOIN users AS issuer ON warnings.issued_by = issuer.id
            WHERE warnings.user_id = %s
            ORDER BY warnings.created_at DESC
        ''', (target['id'],))
        warnings_list = cursor.fetchall()
 
        return jsonify({
            'is_banned': target['is_banned'],
            'total_warnings': len(warnings_list),
            'warnings': warnings_list
        })
    finally:
        release_db(conn)

#Переписка с поддержкой
@app.route('/tickets', methods=['POST'])
@require_token
def create_ticket():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
 
        subject = request.json.get('subject')
        text = request.json.get('text')
 
        if not subject or not text:
            return {'error': 'Укажи тему и текст обращения'}, 400
 
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        user = cursor.fetchone()
        if not user:
            return {'error': 'User not found'}, 404
 
        # создаём тикет
        cursor.execute('''
            INSERT INTO support_tickets (user_id, subject)
            VALUES (%s, %s) RETURNING id
        ''', (user['id'], subject))
        ticket_id = cursor.fetchone()['id']
 
        # первое сообщение в переписке — это сам текст обращения
        cursor.execute('''
            INSERT INTO ticket_messages (ticket_id, sender_id, text)
            VALUES (%s, %s, %s)
        ''', (ticket_id, user['id'], text))
 
        conn.commit()
        return jsonify({'ticket_id': ticket_id, 'status': 'created'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)
 
 
@app.route('/tickets/my')
@require_token
def my_tickets():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        user = cursor.fetchone()
        if not user:
            return {'error': 'User not found'}, 404
 
        cursor.execute('''
            SELECT id, subject, status, created_at
            FROM support_tickets
            WHERE user_id = %s
            ORDER BY created_at DESC
        ''', (user['id'],))
        tickets = cursor.fetchall()
        return jsonify(tickets)
    finally:
        release_db(conn)
 
 
@app.route('/tickets/all')
@require_token
@require_trener
def all_tickets():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('''
            SELECT support_tickets.id, support_tickets.subject,
                   support_tickets.status, support_tickets.created_at,
                   users.nickname AS author
            FROM support_tickets
            JOIN users ON support_tickets.user_id = users.id
            ORDER BY support_tickets.created_at DESC
        ''')
        tickets = cursor.fetchall()
        return jsonify(tickets)
    finally:
        release_db(conn)
 
 
@app.route('/tickets/<int:ticket_id>')
@require_token
def get_ticket(ticket_id):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
 
        # узнаём кто я и кто владелец тикета — чтобы посторонний не мог читать чужую переписку
        cursor.execute('SELECT id, role FROM users WHERE nickname = %s', (request.user,))
        me = cursor.fetchone()
        if not me:
            return {'error': 'User not found'}, 404
 
        cursor.execute('SELECT user_id, subject, status FROM support_tickets WHERE id = %s', (ticket_id,))
        ticket = cursor.fetchone()
        if not ticket:
            return {'error': 'Ticket not found'}, 404
 
        # доступ: либо владелец тикета, либо любой тренер (поддержка)
        if me['id'] != ticket['user_id'] and me['role'] != 'trener':
            return {'error': 'Not authorized'}, 403
 
        cursor.execute('''
            SELECT ticket_messages.id, ticket_messages.text,
                   ticket_messages.created_at, users.nickname AS sender
            FROM ticket_messages
            JOIN users ON ticket_messages.sender_id = users.id
            WHERE ticket_id = %s
            ORDER BY ticket_messages.created_at ASC
        ''', (ticket_id,))
        messages = cursor.fetchall()
 
        return jsonify({
            'subject': ticket['subject'],
            'status': ticket['status'],
            'messages': messages
        })
    finally:
        release_db(conn)
 
 
@app.route('/tickets/<int:ticket_id>/reply', methods=['POST'])
@require_token
def reply_ticket(ticket_id):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
 
        text = request.json.get('text')
        if not text:
            return {'error': 'Текст сообщения не может быть пустым'}, 400
 
        cursor.execute('SELECT id, role FROM users WHERE nickname = %s', (request.user,))
        me = cursor.fetchone()
        if not me:
            return {'error': 'User not found'}, 404
 
        cursor.execute('SELECT user_id, status FROM support_tickets WHERE id = %s', (ticket_id,))
        ticket = cursor.fetchone()
        if not ticket:
            return {'error': 'Ticket not found'}, 404
 
        if me['id'] != ticket['user_id'] and me['role'] != 'trener':
            return {'error': 'Not authorized'}, 403
 
        if ticket['status'] == 'closed':
            return {'error': 'Тикет закрыт, нельзя отвечать'}, 400
 
        cursor.execute('''
            INSERT INTO ticket_messages (ticket_id, sender_id, text)
            VALUES (%s, %s, %s) RETURNING id
        ''', (ticket_id, me['id'], text))
        message_id = cursor.fetchone()['id']
 
        # если ответил тренер — статус "отвечено", если клиент дописал — статус "открыт" снова
        new_status = 'answered' if me['role'] == 'trener' else 'open'
        cursor.execute('UPDATE support_tickets SET status = %s WHERE id = %s', (new_status, ticket_id))
 
        conn.commit()
        log_event(me['id'], 'ticket_reply', f'Ответ в тикете #{ticket_id}')
        return jsonify({'message_id': message_id, 'status': 'sent'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)
 
 
@app.route('/tickets/<int:ticket_id>/close', methods=['PUT'])
@require_token
def close_ticket(ticket_id):
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
 
        cursor.execute('SELECT id, role FROM users WHERE nickname = %s', (request.user,))
        me = cursor.fetchone()
        if not me:
            return {'error': 'User not found'}, 404
 
        cursor.execute('SELECT user_id FROM support_tickets WHERE id = %s', (ticket_id,))
        ticket = cursor.fetchone()
        if not ticket:
            return {'error': 'Ticket not found'}, 404
 
        if me['id'] != ticket['user_id'] and me['role'] != 'trener':
            return {'error': 'Not authorized'}, 403
 
        cursor.execute('UPDATE support_tickets SET status = %s WHERE id = %s', ('closed', ticket_id))
        conn.commit()
        return jsonify({'status': 'closed'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)




#PDF файл
try:
    pdfmetrics.registerFont(TTFont('Arial', 'C:/Windows/Fonts/arial.ttf'))
    pdfmetrics.registerFont(TTFont('DejaVuSans', 'C:/Windows/Fonts/arial.ttf'))
    pdfmetrics.registerFont(TTFont('DejaVuSans-Bold', 'C:/Windows/Fonts/arial.ttf'))
except Exception:
    pass

def _base_styles():
    """Общие стили для всех трёх документов — чтобы не дублировать код"""
    styles = getSampleStyleSheet()
    return {
        'title': ParagraphStyle('TitleCustom', parent=styles['Title'],
            fontName='DejaVuSans-Bold', fontSize=20, spaceAfter=4, alignment=TA_CENTER),
        'subtitle': ParagraphStyle('SubtitleCustom', parent=styles['Normal'],
            fontName='DejaVuSans', fontSize=10, textColor=colors.grey, alignment=TA_CENTER),
        'section': ParagraphStyle('Section', parent=styles['Heading2'],
            fontName='DejaVuSans-Bold', fontSize=13, spaceBefore=14, spaceAfter=6,
            textColor=colors.HexColor('#1c2030')),
        'normal': ParagraphStyle('NormalCustom', parent=styles['Normal'],
            fontName='DejaVuSans', fontSize=11),
        'total': ParagraphStyle('TotalCustom', parent=styles['Normal'],
            fontName='DejaVuSans-Bold', fontSize=13, spaceBefore=10,
            textColor=colors.HexColor('#1c2030')),
    }

def _styled_table(data, col_widths, header_bg='#1c2030'):
    """Общий стиль таблицы — переиспользуется во всех трёх документах"""
    table = Table(data, colWidths=col_widths)
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(header_bg)),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'DejaVuSans-Bold'),
        ('FONTNAME', (0, 1), (-1, -1), 'DejaVuSans'),
        ('FONTSIZE', (0, 0), (-1, -1), 9),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#dddddd')),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f7f7f9')]),
    ]))
    return table

def generate_match_statement_pdf(user, matches):
    """
    Выписка из личного кабинета пользователя — все его матчи
    с подведением общего итога (суммарное изменение MMR)
    """
    s = _base_styles()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
        topMargin=20*mm, bottomMargin=20*mm, leftMargin=20*mm, rightMargin=20*mm)
    story = []

    story.append(Paragraph("Выписка из личного кабинета", s['title']))
    story.append(Paragraph(f"Игрок: {user['nickname']}  |  Дата формирования: {datetime.now().strftime('%d.%m.%Y %H:%M')}", s['subtitle']))
    story.append(Spacer(1, 14))

    if not matches:
        story.append(Paragraph("Матчей в истории не найдено.", s['normal']))
    else:
        table_data = [['№', 'Дата', 'Герой', 'Результат', 'Изменение MMR']]
        total_change = 0

        for i, m in enumerate(matches, 1):
            sign = 1 if m['result'] == 'Win' else -1
            change = sign * int(m['point'])
            total_change += change
            date_str = m['created_at'].strftime('%d.%m.%Y') if m.get('created_at') else '—'
            table_data.append([
                str(i), date_str, m['hero'], m['result'],
                f"{'+' if change >= 0 else ''}{change}"
            ])

        story.append(_styled_table(table_data, [15*mm, 30*mm, 45*mm, 35*mm, 35*mm]))
        story.append(Spacer(1, 14))

        sign = '+' if total_change >= 0 else ''
        story.append(Paragraph(
            f"ИТОГО изменение MMR за весь период: {sign}{total_change}  "
            f"(всего матчей: {len(matches)})",
            s['total']
        ))

    doc.build(story)
    buffer.seek(0)
    return buffer

@app.route('/export/<string:nickname>/statement')
@require_token
def export_match_statement(nickname):
    if request.user != nickname:
        return {'error': 'Можно скачать только свою выписку'}, 403

    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('SELECT nickname FROM users WHERE nickname = %s', (nickname,))
        user = cursor.fetchone()
        if not user:
            return {'error': 'User not found'}, 404

        cursor.execute('''
            SELECT matches.hero, matches.result, matches.point, matches.created_at
            FROM matches
            JOIN users ON matches.user_id = users.id
            WHERE users.nickname = %s
            ORDER BY matches.created_at ASC
        ''', (nickname,))
        matches = cursor.fetchall()

        pdf_buffer = generate_match_statement_pdf(user, matches)
        return send_file(pdf_buffer, mimetype='application/pdf',
                          as_attachment=True, download_name=f'{nickname}_statement.pdf')
    finally:
        release_db(conn)

def generate_trainers_pricelist_pdf(trainers, min_mmr):
    """
    Аналог прайс-листа — список тренеров отфильтрованных
    по выбранной категории (минимальный порог MMR)
    """
    s = _base_styles()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
        topMargin=20*mm, bottomMargin=20*mm, leftMargin=20*mm, rightMargin=20*mm)
    story = []

    story.append(Paragraph("Список тренеров", s['title']))
    story.append(Paragraph(
        f"Категория: MMR от {min_mmr}  |  Дата формирования: {datetime.now().strftime('%d.%m.%Y %H:%M')}",
        s['subtitle']
    ))
    story.append(Spacer(1, 14))

    if not trainers:
        story.append(Paragraph("Тренеров в данной категории не найдено.", s['normal']))
    else:
        table_data = [['№', 'Никнейм', 'MMR']]
        for i, t in enumerate(trainers, 1):
            table_data.append([str(i), t['nickname'], str(t['mmr'])])

        story.append(_styled_table(table_data, [20*mm, 80*mm, 40*mm], header_bg='#c8a84b'))
        story.append(Spacer(1, 14))
        story.append(Paragraph(f"Всего тренеров в категории: {len(trainers)}", s['total']))

    doc.build(story)
    buffer.seek(0)
    return buffer

@app.route('/export/trainers/pricelist')
def export_trainers_pricelist():
    min_mmr = request.args.get('min_mmr', default=0, type=int)

    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('''
            SELECT nickname, mmr FROM users
            WHERE role = %s AND mmr >= %s
            ORDER BY mmr DESC
        ''', ('trener', min_mmr))
        trainers = cursor.fetchall()

        pdf_buffer = generate_trainers_pricelist_pdf(trainers, min_mmr)
        return send_file(pdf_buffer, mimetype='application/pdf',
                          as_attachment=True, download_name=f'trainers_from_{min_mmr}mmr.pdf')
    finally:
        release_db(conn)


MONTHS_RU = {
    1: 'Январь', 2: 'Февраль', 3: 'Март', 4: 'Апрель',
    5: 'Май', 6: 'Июнь', 7: 'Июль', 8: 'Август',
    9: 'Сентябрь', 10: 'Октябрь', 11: 'Ноябрь', 12: 'Декабрь'
}

def generate_trainings_report_pdf(rows, date_from, date_to):
    """
    Отчёт о проведённых тренировках за период
    с группировкой по месяцам и подведением группового
    и общего итогов
    """
    s = _base_styles()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
        topMargin=20*mm, bottomMargin=20*mm, leftMargin=20*mm, rightMargin=20*mm)
    story = []

    story.append(Paragraph("Отчёт о тренировках", s['title']))
    story.append(Paragraph(
        f"Период: {date_from} — {date_to}  |  Сформировано: {datetime.now().strftime('%d.%m.%Y %H:%M')}",
        s['subtitle']
    ))
    story.append(Spacer(1, 14))

    if not rows:
        story.append(Paragraph("Тренировок за указанный период не найдено.", s['normal']))
    else:
        grand_total = 0

        for row in rows:
            month_num = row['month'].month
            year = row['month'].year
            count = row['count']
            grand_total += count

            story.append(Paragraph(f"{MONTHS_RU[month_num]} {year}", s['section']))
            table_data = [['Показатель', 'Значение'],
                           ['Проведено тренировок', str(count)]]
            story.append(_styled_table(table_data, [80*mm, 60*mm]))
            story.append(Paragraph(f"Итог за месяц: {count} тренировок", s['normal']))
            story.append(Spacer(1, 6))

        story.append(Spacer(1, 10))
        story.append(Paragraph(f"ОБЩИЙ ИТОГ за период: {grand_total} тренировок", s['total']))

    doc.build(story)
    buffer.seek(0)
    return buffer

@app.route('/export/trainings/report')
@require_token
@require_trener
def export_trainings_report():
    date_from = request.args.get('from')  
    date_to = request.args.get('to')

    if not date_from or not date_to:
        return {'error': 'Укажи параметры from и to в формате YYYY-MM-DD'}, 400

    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        cursor.execute('''
            SELECT DATE_TRUNC('month', scheduled_at) AS month, COUNT(*) AS count
            FROM training_sessions
            WHERE scheduled_at BETWEEN %s AND %s
              AND status = 'confirmed'
            GROUP BY DATE_TRUNC('month', scheduled_at)
            ORDER BY month ASC
        ''', (date_from, date_to))
        rows = cursor.fetchall()

        pdf_buffer = generate_trainings_report_pdf(rows, date_from, date_to)
        return send_file(pdf_buffer, mimetype='application/pdf',
                          as_attachment=True, download_name=f'trainings_report_{date_from}_to_{date_to}.pdf')
    finally:
        release_db(conn)



#админ панель
@app.route('/admin/heroes', methods=['POST'])
@require_token
@require_trener
def admin_add_hero():
    conn = get_db()
    try:
        cursor = conn.cursor()
        name = request.json.get('name')
        category = request.json.get('category')

        if not name:
            return {'error': 'Укажи имя героя'}, 400

        cursor.execute('''
            INSERT INTO heroes (name, category) VALUES (%s, %s) RETURNING id
        ''', (name, category))
        hero_id = cursor.fetchone()[0]
        conn.commit()
        return jsonify({'id': hero_id, 'status': 'created'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)


@app.route('/admin/heroes/<int:hero_id>', methods=['PUT'])
@require_token
@require_trener
def admin_edit_hero(hero_id):
    conn = get_db()
    try:
        cursor = conn.cursor()
        name = request.json.get('name')
        category = request.json.get('category')

        cursor.execute('SELECT id FROM heroes WHERE id = %s', (hero_id,))
        if not cursor.fetchone():
            return {'error': 'Hero not found'}, 404

        cursor.execute('''
            UPDATE heroes SET name = %s, category = %s WHERE id = %s
        ''', (name, category, hero_id))
        conn.commit()
        return jsonify({'status': 'updated'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)

@app.route('/admin/heroes/<int:hero_id>', methods=['DELETE'])
@require_token
@require_trener
def admin_delete_hero(hero_id):
    # "удаление" — это просто помечаем is_active = FALSE, не трогаем саму строку
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM heroes WHERE id = %s', (hero_id,))
        if not cursor.fetchone():
            return {'error': 'Hero not found'}, 404

        cursor.execute('UPDATE heroes SET is_active = FALSE WHERE id = %s', (hero_id,))
        conn.commit()
        return jsonify({'status': 'deactivated'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)


@app.route('/admin/heroes')
def all_heroes():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('SELECT * FROM heroes WHERE is_active = TRUE ORDER BY name')
        heroes = cursor.fetchall()
        return jsonify(heroes)
    finally:
        release_db(conn)

@app.route('/admin/users/<string:nickname>', methods=['PUT'])
@require_token
@require_trener
def admin_edit_user(nickname):
    conn = get_db()
    try:
        cursor = conn.cursor()
        mmr = request.json.get('mmr')

        cursor.execute('SELECT id FROM users WHERE nickname = %s', (nickname,))
        if not cursor.fetchone():
            return {'error': 'User not found'}, 404

        cursor.execute('UPDATE users SET mmr = %s WHERE nickname = %s', (mmr, nickname))
        conn.commit()
        return jsonify({'status': 'updated'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)

@app.route('/admin/users/<string:nickname>', methods=['DELETE'])
@require_token
@require_trener
def admin_delete_user(nickname):
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (nickname,))
        if not cursor.fetchone():
            return {'error': 'User not found'}, 404

        cursor.execute('UPDATE users SET is_banned = TRUE WHERE nickname = %s', (nickname,))
        conn.commit()
        return jsonify({'status': 'deactivated'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)

@app.route('/admin/users/<string:nickname>/restore', methods=['PUT'])
@require_token
@require_trener
def admin_restore_user(nickname):
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute('UPDATE users SET is_banned = FALSE WHERE nickname = %s', (nickname,))
        conn.commit()
        return jsonify({'status': 'restored'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)

@app.route('/admin/matches/<int:match_id>', methods=['PUT'])
@require_token
@require_trener
def admin_edit_match(match_id):
    conn = get_db()
    try:
        cursor = conn.cursor()
        hero = request.json.get('hero')
        result = request.json.get('result')
        point = request.json.get('point')

        cursor.execute('SELECT id FROM matches WHERE id = %s', (match_id,))
        if not cursor.fetchone():
            return {'error': 'Match not found'}, 404

        cursor.execute('''
            UPDATE matches SET hero = %s, result = %s, point = %s WHERE id = %s
        ''', (hero, result, point, match_id))
        conn.commit()
        return jsonify({'status': 'updated'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)

@app.route('/admin/matches/<int:match_id>', methods=['DELETE'])
@require_token
@require_trener
def admin_delete_match(match_id):
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM matches WHERE id = %s', (match_id,))
        if not cursor.fetchone():
            return {'error': 'Match not found'}, 404

        cursor.execute('DELETE FROM matches WHERE id = %s', (match_id,))
        conn.commit()
        return jsonify({'status': 'deleted'})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)

@app.route('/admin/logs')
@require_token
@require_trener
def admin_view_logs():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('''
            SELECT event_logs.id, event_logs.event_type, event_logs.details,
                   event_logs.created_at, users.nickname
            FROM event_logs
            LEFT JOIN users ON event_logs.user_id = users.id
            ORDER BY event_logs.created_at DESC
            LIMIT 100
        ''')
        logs = cursor.fetchall()
        return jsonify(logs)
    finally:
        release_db(conn)

#рекомендации
@app.route('/recommendations/newest')
def newest_heroes():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('''
            SELECT id, name, category, created_at
            FROM heroes
            WHERE is_active = TRUE
            ORDER BY created_at DESC NULLS LAST
            LIMIT 3
        ''')
        heroes = cursor.fetchall()
        return jsonify(heroes)
    finally:
        release_db(conn)

@app.route('/recommendations/popular')
def popular_heroes():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('''
            SELECT 
                h.id,
                h.name, 
                h.category,
                COUNT(m.id) as match_count
            FROM heroes h
            LEFT JOIN matches m ON m.hero = h.name
            WHERE h.is_active = TRUE
            GROUP BY h.id, h.name, h.category
            ORDER BY match_count DESC
            LIMIT 3
        ''')
        heroes = cursor.fetchall()
        return jsonify(heroes)
    finally:
        release_db(conn)

@app.route('/recommendations/top-rated')
def top_rated_heroes():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute('''
            SELECT 
                h.id,
                h.name, 
                h.category,
                ROUND(AVG(hr.rating)::numeric, 1) as avg_rating,
                COUNT(hr.id) as rating_count
            FROM heroes h
            JOIN hero_ratings hr ON h.id = hr.hero_id
            WHERE h.is_active = TRUE
            GROUP BY h.id, h.name, h.category
            HAVING COUNT(hr.id) >= 1  -- минимум 1 оценка
            ORDER BY avg_rating DESC
            LIMIT 3
        ''')
        heroes = cursor.fetchall()
        return jsonify(heroes)
    finally:
        release_db(conn)

@app.route('/heroes/<int:hero_id>/rate', methods=['POST'])
@require_token
def rate_hero(hero_id):
    conn = get_db()
    try:
        cursor = conn.cursor()
        rating = request.json.get('rating')
        
        if rating is None or not (0 <= rating <= 10):
            return {'error': 'Оценка должна быть от 0 до 10'}, 400
        
        
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        user = cursor.fetchone()
        if not user:
            return {'error': 'User not found'}, 404
        
        
        cursor.execute('SELECT id FROM heroes WHERE id = %s AND is_active = TRUE', (hero_id,))
        if not cursor.fetchone():
            return {'error': 'Hero not found'}, 404
        
        
        cursor.execute('''
            INSERT INTO hero_ratings (user_id, hero_id, rating)
            VALUES (%s, %s, %s)
            ON CONFLICT (user_id, hero_id) 
            DO UPDATE SET rating = EXCLUDED.rating, created_at = CURRENT_TIMESTAMP
            RETURNING id
        ''', (user[0], hero_id, rating))
        
        conn.commit()
        return jsonify({'status': 'rated', 'rating': rating})
    except Exception as e:
        conn.rollback()
        return {'error': str(e)}, 500
    finally:
        release_db(conn)


@app.route('/heroes/<int:hero_id>/my-rating')
@require_token
def get_my_rating(hero_id):
    conn = get_db()
    try:
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        user = cursor.fetchone()
        if not user:
            return {'error': 'User not found'}, 404
        
        cursor.execute('''
            SELECT rating FROM hero_ratings 
            WHERE user_id = %s AND hero_id = %s
        ''', (user[0], hero_id))
        rating = cursor.fetchone()
        
        return jsonify({'rating': rating[0] if rating else None})
    finally:
        release_db(conn)


@app.route('/recommendations/personal')
@require_token
def personal_recommendations():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        
        
        cursor.execute('SELECT id FROM users WHERE nickname = %s', (request.user,))
        user = cursor.fetchone()
        if not user:
            return {'error': 'User not found'}, 404
        
        user_id = user['id']
        
        
        cursor.execute('''
            SELECT DISTINCT hero FROM matches WHERE user_id = %s
        ''', (user_id,))
        my_heroes = [row['hero'] for row in cursor.fetchall()]
        
        if len(my_heroes) < 2:
            return jsonify({
                'message': 'Нужно сыграть минимум на 2 разных героях для получения рекомендаций',
                'recommendations': []
            })
        
        
        cursor.execute('''
            SELECT DISTINCT m.user_id
            FROM matches m
            WHERE m.hero = ANY(%s) 
            AND m.user_id != %s
            GROUP BY m.user_id
            HAVING COUNT(DISTINCT m.hero) >= 2
            LIMIT 10
        ''', (my_heroes, user_id))
        
        similar_users = [row['user_id'] for row in cursor.fetchall()]
        
        if not similar_users:
            return jsonify({
                'message': 'Не найдено похожих игроков',
                'recommendations': []
            })
        
        
        cursor.execute('''
            SELECT 
                m.hero,
                COUNT(DISTINCT m.user_id) as players_count,
                COUNT(m.id) as match_count
            FROM matches m
            WHERE m.user_id = ANY(%s)
            AND m.hero NOT IN (
                SELECT DISTINCT hero FROM matches WHERE user_id = %s
            )
            GROUP BY m.hero
            ORDER BY players_count DESC, match_count DESC
            LIMIT 3
        ''', (similar_users, user_id))
        
        recommendations = cursor.fetchall()
        
        return jsonify({
            'based_on_heroes': my_heroes,
            'similar_players_count': len(similar_users),
            'recommendations': recommendations
        })
        
    except Exception as e:
        return {'error': str(e)}, 500
    finally:
        release_db(conn)


@app.route('/recommendations/all')
def all_recommendations():
    conn = get_db()
    try:
        cursor = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        
        # Новинки
        cursor.execute('''
            SELECT id, name, category, created_at
            FROM heroes
            WHERE is_active = TRUE
            ORDER BY created_at DESC NULLS LAST
            LIMIT 3
        ''')
        newest = cursor.fetchall()
        
        
        cursor.execute('''
            SELECT 
                h.id,
                h.name, 
                h.category,
                COUNT(m.id) as match_count
            FROM heroes h
            LEFT JOIN matches m ON m.hero = h.name
            WHERE h.is_active = TRUE
            GROUP BY h.id, h.name, h.category
            ORDER BY match_count DESC
            LIMIT 3
        ''')
        popular = cursor.fetchall()
        
        
        cursor.execute('''
            SELECT 
                h.id,
                h.name, 
                h.category,
                ROUND(AVG(hr.rating)::numeric, 1) as avg_rating,
                COUNT(hr.id) as rating_count
            FROM heroes h
            JOIN hero_ratings hr ON h.id = hr.hero_id
            WHERE h.is_active = TRUE
            GROUP BY h.id, h.name, h.category
            HAVING COUNT(hr.id) >= 1
            ORDER BY avg_rating DESC
            LIMIT 3
        ''')
        top_rated = cursor.fetchall()
        
        return jsonify({
            'newest': newest,
            'popular': popular,
            'top_rated': top_rated
        })
    finally:
        release_db(conn)






async def ws_main():
    server = await websockets.serve(handle, '', 9001)
    await server.wait_closed()

def run_ws():
    asyncio.run(ws_main())

if __name__ == '__main__':

    ws_thread = threading.Thread(target=run_ws)
    ws_thread.daemon = True
    ws_thread.start()

    app.run(host='0.0.0.0', port=9000)






# С таблицей friends
# GET  /friends/leaderboard — рейтинг друзей по MMR


# def log_request(f):
#     @wraps(f)
#     def wrapper(*args, **kwargs):
#         path = request.path
#         method = request.method
#         user = getattr(request, 'user', 'unknown')
#         print(f'[{method}] {path} - пользователь {user}')
#         return f(*args, **kwargs)  
#     return wrapper 