from fastapi.routing import APIRouter
from fastapi.responses import JSONResponse, FileResponse,RedirectResponse
from fastapi import Depends,Cookie,Form,HTTPException,Body,WebSocket,Request, Header,Query
from database import get_db
import bcrypt
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select,text,desc
from models import User,Lot, Bid,Message
from logger import logger
from auth import create_token,get_by_token,token_check
from datetime import timedelta,datetime
import redis.asyncio as redis
import os
import aio_pika as pika
from aio_pika.exceptions import DeliveryError,PublishError
import json
from connetions import ConnectionManager
from prometheus_client import Counter,Gauge
import secrets
import asyncio

router=APIRouter()
REDIS_URL=os.getenv('REDIS_URL')
if REDIS_URL:r=redis.from_url(REDIS_URL, decode_responses=True)
else: r=redis.Redis(decode_responses=True)

background_tasks=set()

async def delete_keys(name:str):
    cursor=0
    while True:
        cursor, keys= await r.scan(cursor=cursor, match=name, count=100)
        if keys:
            await r.delete(*keys)
        if cursor==0:
            break

def spawn(coro):
    t = asyncio.create_task(coro)
    background_tasks.add(t)
    t.add_done_callback(background_tasks.discard)
    return t

connection=None
channel=None
manager=ConnectionManager()
LOTS_COUNTER=Counter('lots_counter','Created lots counter')
ACTIVE_LOTS_COUNTER=Gauge('active_lots_counter','Active lots counter')

async def listen_for_auth():
    pubsub=r.pubsub()
    await pubsub.subscribe('auth_ws')
    async for message in pubsub.listen():
        if message['type']=='message':
            data=json.loads(message['data'])
            await manager.authsend(data)

@router.on_event('startup')
async def startup():
    global connection,channel
    connection=await pika.connect_robust(os.getenv('RABBITMQ_URL',None))
    channel=await connection.channel(publisher_confirms=True)
    await channel.set_qos(prefetch_count=1)
    spawn(listen_for_auth())

@router.websocket('/ws/lots')
async def web_lost(websocket:WebSocket, access_token=Cookie(), db:AsyncSession=Depends(get_db)):
    await get_by_token(access_token,db)
    await manager.connect(websocket)
    while True:
        try:
            await websocket.receive_text()
        except:
            await manager.disconnect(websocket)

@router.websocket('/ws/authentication')
async def authentication(websocket:WebSocket):
    await manager.auth_connect(websocket)
    while True:
        try:
            await websocket.receive_text()
        except:
            await manager.auth_disconnect(websocket)

@router.post('/reg')
async def reg(db:AsyncSession=Depends(get_db), name=Form(), password=Form()):
    result=(await db.execute(select(User).filter(User.name==name))).first()
    if result: raise HTTPException(409,'Такой пользователь уже есть!')
    target=User(name=name, password=bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode())
    try:
        db.add(target)
        await db.commit()
        logger.info(f'New user: {name}')
        return RedirectResponse('/',status_code=303, headers={'username':name})
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409,'Такой пользователь уже есть!')

@router.post('/login')
async def log(request:Request,db:AsyncSession=Depends(get_db), name=Form(), password=Form()):
    result=(await db.execute(select(User).filter(User.name==name))).first()
    if not(result): raise HTTPException(401,'Неправильный логин или пароль!')
    user=result[0]
    if not(bcrypt.checkpw(password.encode(), user.password.encode())): 
        raise HTTPException(401,'Неправильный логин или пароль!')
    response=RedirectResponse('/mainpage',status_code=303)
    session_id=secrets.token_hex(16)
    message_rabbitmq=pika.Message(json.dumps({'user':user.name,'type':'alert', 'ip':str(request.scope['client'][0]), 'session_id':session_id}).encode())
    try:
        await channel.default_exchange.publish(routing_key='main_queue', message=message_rabbitmq) #type:ignore
    except (DeliveryError, PublishError) as e: logger.info(f'DeliveryError! ID:{message_rabbitmq.correlation_id}\nReason:{e.reason}')
    if not(user.fa2):
        response=RedirectResponse('/mainpage',status_code=303, headers={'username':user.name})
        refresh=create_token(name, timedelta(days=30), u=user.token_version)
        response.set_cookie('access_token', create_token(name, timedelta(minutes=60), u=user.token_version),path='/')
        response.set_cookie('refresh_token', refresh, max_age=3600*24*30, path='/')
        user.refresh_token=refresh
        await db.commit()
        return response
    else:
        await r.setex(f'2fa:{session_id}', 300, user.id)
        response=RedirectResponse(f'/2fa?session_id={session_id}', status_code=303,headers={'username':user.name})
        return response

@router.post('/api/login')
async def log_api(name=Form(), password=Form(), db:AsyncSession=Depends(get_db)):
    result=(await db.execute(select(User).filter(User.name==name))).first()
    if not(result):
        raise HTTPException(401,'Неправильный логин или пароль!')
    user=result[0]
    if user.fa2:
        return JSONResponse({'message':'We recommend you to login with /login endpoint. Account has a 2FA'}, status_code=403)
    if not(bcrypt.checkpw(password.encode(), user.password.encode())):
        raise HTTPException(401,'Неправильный логин или пароль!')
    refresh=create_token(user.name,timedelta=timedelta(days=30), u=user.token_version)
    access_token=create_token(user.name,timedelta=timedelta(minutes=30), u=user.token_version)
    user.refresh_token=refresh
    await db.commit()
    return JSONResponse({'refresh_token':refresh,'access_token':access_token, 'type':'bearer', 'username':user.name}, headers={'username':user.name})
    
@router.post('/refresh')
async def refresh(request:Request,refresh_token=Cookie(), db:AsyncSession=Depends(get_db), request_id:str=Header(None, alias='x-request-id')):
    user=await get_by_token(refresh_token,db, request_id)
    await token_check(refresh_token, user.token_version)
    if not(user.refresh_token==refresh_token): 
        logger.info(f'Refresh failed for user: {user.name}')        
        return JSONResponse({'message':'Неправильный токен'},status_code=401, headers={'x-request-id':request_id, 'username':user.name})
    response=JSONResponse({'status':'ok'},headers={'username':user.name})
    response.set_cookie('access_token',create_token(user.name, timedelta(hours=1), u=user.token_version),path='/')
    logger.info(f'Refresh successful for user: {user.name}')    
    return response

@router.get('/confirm')
async def confirm(session_id=Query(), db:AsyncSession=Depends(get_db)):
    user_id=await r.get(f'2fa_confirmed:{session_id}')
    if not(user_id): return RedirectResponse('/', status_code=303)
    result=(await db.execute(select(User).filter(User.id==int(user_id)))).first()
    if not result: raise HTTPException(404,'Такого пользователя нет')
    user=result[0]
    refresh=create_token(user.name, timedelta(days=30), u=user.token_version)
    response=RedirectResponse('/mainpage',status_code=303 ,headers={'username':user.name})
    response.set_cookie('access_token', create_token(user.name, timedelta(minutes=60), u=user.token_version),path='/')
    response.set_cookie('refresh_token', refresh, max_age=3600*24*30, path='/')
    logger.info(f'Successful confirm for user: {user.name}')
    return response

@router.get('/logout')
async def logout():
    response=RedirectResponse('/',status_code=303)
    response.delete_cookie('access_token')
    response.delete_cookie('refresh_token')
    return response

@router.post('/lots')
async def add_lot(data=Body(), access_token=Cookie(), db:AsyncSession=Depends(get_db)):
    user=await get_by_token(access_token,db)
    await token_check(access_token, user.token_version)
    if datetime.strptime(data['ends_at'].replace('T',' '),"%Y-%m-%d %H:%M")<datetime.now():
        raise HTTPException(400,'Дата должна быть позже настоящей!')
    target=Lot(title=data['title'], user_id=user.id, start_price=int(data['price']), current_price=int(data['price']),ends_at=datetime.strptime(data['ends_at'].replace('T',' '), "%Y-%m-%d %H:%M"), contact=data['contact'])
    db.add(target)
    await db.commit()
    await delete_keys('lots*')
    logger.info(f'New lot: {data['title']}')
    LOTS_COUNTER.inc()
    await manager.broadcast({'type':'bid'})
    return JSONResponse({'status':'ok'}, headers={'username':user.name})

@router.get('/lots')
async def get_lots(access_token=Cookie(), db:AsyncSession=Depends(get_db)):
    user=await get_by_token(access_token,db)
    await token_check(access_token, user.token_version)
    data=await r.get(f'lots:{user.name}')
    if data: return JSONResponse({'lots':json.loads(data)}, headers={'username':user.name})
    lots=(await db.execute(text(f'''
    SELECT 
        lots.id AS li,
        lots.title AS lt,
        lots.current_price AS cp,
        lots.ends_at AS en,
        lots.contact AS c,
        bids.by AS leader,
        bids.price AS max_price,
        lots.user_id
    FROM lots
    LEFT JOIN bids ON bids.lot_id = lots.id
    WHERE lots.ends_at > CURRENT_TIMESTAMP and lots.deleted_at is NULL
    AND (bids.price IS NULL OR bids.price = (
        SELECT MAX(price) FROM bids WHERE lot_id = lots.id
    ))
    ORDER BY CASE WHEN lots.user_id IN ({user.id}) THEN 0 ELSE 1 END, lots.user_id, lots.ends_at
    '''))).all()
    all_lots=[]
    if lots:
        for i in lots:
            try: all_lots.append({'id':i[0], 'title':i[1],'current_price':i[2],'ends_at':i[3], 'leader':i[5], 'contact':i[4], 'is_owner':1 if i[-1]==user.id else 0})
            except Exception as e: break
    ACTIVE_LOTS_COUNTER.set(len(all_lots))
    await r.setex(f'lots:{user.name}',60, json.dumps(all_lots))
    return JSONResponse({'lots':all_lots, 'username':user.name}, headers={'username':user.name})

@router.patch('/rename/{id}')
async def rename_lot(id:int, access_token=Cookie(), db:AsyncSession=Depends(get_db), data=Body()):
    user=await get_by_token(access_token,db)
    await token_check(access_token, user.token_version)
    result=(await db.execute(select(Lot).filter(Lot.id==id))).first()
    if not(result): raise HTTPException(404,'Такого лота нет!')
    lot=result[0]
    if lot.deleted_at:
        raise HTTPException(404,'Лот был удален')
    if lot.user_id!=user.id:
        raise HTTPException(403,'Этот лот не принадлежит Вам!')
    lot.title=data['new_name']
    await db.commit()
    await delete_keys('lots*')
    await manager.broadcast({'type':'bid'})
    return JSONResponse({'status':'ok'}, headers={'username':user.name})

@router.patch('/restore/{id}')
async def restore_lot(id:int, access_token=Cookie(), db:AsyncSession=Depends(get_db)):
    user=await get_by_token(access_token,db)
    await token_check(access_token, user.token_version)
    result=(await db.execute(select(Lot).filter(Lot.id==id))).first()
    if not result: raise HTTPException(404,'Такого лота нет')
    lot=result[0]
    if user.id!=lot.user_id: raise HTTPException(403,'Этот лот не принадлежит Вам!')
    if not(lot.deleted_at): raise HTTPException(400,'Лот не был удален')
    lot.deleted_at=None
    await db.commit()
    await delete_keys('lots*')
    await manager.broadcast({'type':'bid'})
    return JSONResponse({'status':'ok'}, headers={'username':user.name})

@router.post('/lots/{id}/bid')
async def bid_add(id:int, access_token=Cookie(), db:AsyncSession=Depends(get_db), data=Body(), key:str=Header(None, alias='Idenpotincy-key')):
    user=await get_by_token(access_token,db)
    await token_check(access_token, user.token_version)
    key_data= await r.get(f'keys:{key}')
    if key_data: raise HTTPException(409,'Повторный запрос')
    await r.setex(f'keys:{key}', 3600, str(key))
    result=(await db.execute(text(f'''
    select lots.id, lots.current_price, MAX(bids.by), MAX(bids.price), lots.ends_at, lots.title, bids.lot_id, lots.lot_extension, lots.deleted_at
    from lots
    full outer JOIN bids ON lots.id=bids.lot_id
    where lots.id={id}
    GROUP BY lots.id, lots.current_price, lots.ends_at, lots.title, lots.lot_extension, lots.deleted_at;
    '''))).first()
    if not(result): raise HTTPException(404,'Такого лота нет!')
    if result[8]: raise HTTPException(410,'Лот был удален')
    date=result[4]
    if date<datetime.now():raise HTTPException(403,'Аукцион закончился')
    new_price=int(data['amount'])
    if new_price>2147483646:raise HTTPException(400,'Достигнута максимальная сумма ставки')
    if new_price-int(result[1])<10:raise HTTPException(400,'Минимальная ставка: 10 единиц')
    if not(result[3]): 
        if result[1]>new_price:
            raise HTTPException(400,'Ставка должна быть выше текущей')
    elif result[3]>new_price:raise HTTPException(400,'Ставка должна быть выше текущей')
    target=Bid(price=int(data['amount']),by=user.name, lot_id=int(id), user_id=user.id)
    db.add(target)
    await manager.broadcast({'price':int(data['amount']), 'by':user.name, 'lot_id':int(id), 'user_id':user.id, 'type':'bid'})
    await db.execute(text(f'UPDATE lots set current_price={new_price} where id={id}'))
    if date-datetime.now()<timedelta(minutes=1) and result[7]<5: await db.execute(text(f'UPDATE lots SET ends_at = datetime(\'now\', \'+1 minute\') WHERE id = {id}'))
    elif date-datetime.now()<timedelta(minutes=5) and result[7]>=5:
        await db.execute(text(f'UPDATE lots SET ends_at = datetime(\'now\', \'+5 minute\'), lot_extension={int(result[7])+1} WHERE id = {id}'))
        message_rabbitmq=pika.Message(json.dumps({'id':result[0], 'type':'overtime'}).encode())
        try: await channel.default_exchange.publish(routing_key='main_queue', message=message_rabbitmq) #type:ignore
        except (DeliveryError, PublishError) as e: logger.info(f'DeliveryError! ID:{message_rabbitmq.correlation_id}\nReason:{e.reason}')
    await db.commit()
    if result[2]!=user.name and result[2]: 
        message_rabbitmq=pika.Message(json.dumps({'user':result[2], 'title':result[5], 'id':result[0], 'sent':False, 'type':'bid'}).encode())
        try: await channel.default_exchange.publish(routing_key='main_queue', message=message_rabbitmq) #type:ignore 
        except (DeliveryError, PublishError) as e: logger.info(f'DeliveryError! ID:{message_rabbitmq.correlation_id}\nReason:{e.reason}')
    await delete_keys('lots*')
    return JSONResponse({'username':user.name}, headers={'username':user.name})

@router.get('/messages')
async def messages(access_token=Cookie(), db:AsyncSession=Depends(get_db)):
    user=await get_by_token(access_token,db)
    await token_check(access_token, user.token_version)
    data=await r.get(f'{user.name}:messages')
    if data: return JSONResponse({'messages':json.loads(data)}, headers={'username':user.name})
    result=(await db.execute(select(Message).filter(Message.user_id==user.id).order_by(desc(Message.created_at)))).all()
    all_messages=[]
    for i in result:
        message=i[0]
        all_messages.append({'status':message.status, 'text':message.text,'created_at':message.created_at.strftime('%Y.%M.%d %H:%M')})
    await r.setex(f'{user.name}:messages',60,json.dumps(all_messages))
    return JSONResponse({'messages':all_messages, 'username':user.name}, headers={'username':user.name})

@router.delete('/lots/{id}')
async def delete_lot(id:int, access_token=Cookie(), db:AsyncSession=Depends(get_db)):
    user=await get_by_token(access_token,db)
    await token_check(access_token, user.token_version)
    result=(await db.execute(select(Lot).filter(Lot.id==id))).first()
    if not(result): raise HTTPException(404,'Такого лота нет')
    lot=result[0]
    if lot.deleted_at: raise HTTPException(400,'Лот уже удален')
    title=lot.title
    if lot.user_id!=user.id: raise HTTPException(403,'Вы не владелец лота!')
    lot.deleted_at=datetime.now()
    await db.commit()
    await delete_keys('lots*')
    await manager.broadcast({'type':'bid'})
    logger.info(f'Deleted lot: {title}')
    return JSONResponse({'username':user.name}, headers={'username':user.name})

@router.get('/winlot')
async def winlots():
    return FileResponse('templates/wininglots.html')

@router.get('/winlots')
async def load_winlots(access_token=Cookie(), db:AsyncSession=Depends(get_db)):
    user=await get_by_token(access_token,db)
    await token_check(access_token, user.token_version)
    data=await r.get(f'{user.name}:win')
    if data: return JSONResponse({'lots':json.loads(data)}, headers={'username':user.name})
    result=(await db.execute(text(f'''
    select lots.id, lots.title, lots.contact, bids.by, MAX(bids.price), MAX(lots.contact)
    from lots
    INNER join bids ON bids.lot_id=lots.id
    where lots.ends_at<CURRENT_TIMESTAMP and bids.by=:user_name and lots.deleted_at is NULL
    group by lots.id, lots.title, lots.contact, bids.by
    '''), {'user_name':user.name})).all()
    all_winlots=[]
    for i in result:
            try: all_winlots.append({'title':i[1], 'contact':i[-1]})
            except Exception as e: break
    await r.setex(f'{user.name}:win',60, json.dumps(all_winlots))
    return JSONResponse({'lots':all_winlots, 'username':user.name}, headers={'username':user.name})