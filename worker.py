import aio_pika as pika
from fastapi import FastAPI
import os
from logger import logger
import asyncio
import json
from database import SessionLocal
from sqlalchemy import select,text, update
from models import Message,User,Lot
from aiogram import Bot
from aiogram.utils.keyboard import InlineKeyboardBuilder
from datetime import datetime
from aio_pika.exceptions import DeliveryError,PublishError

app=FastAPI()
TOKEN=os.getenv('TOKEN')
if TOKEN:
    bot=Bot(token=TOKEN)

connection=None
channel=None

background_tasks = set()

def spawn(coro):
    t = asyncio.create_task(coro)
    background_tasks.add(t)
    t.add_done_callback(background_tasks.discard)
    return t

async def main():
    queue=await channel.declare_queue('main_queue') #type:ignore
    await channel.declare_queue('retry_queue', arguments={'x-message-ttl': 30000, 'x-dead-letter-exchange': '', 'x-dead-letter-routing-key': 'sites', 'x-queue-type':'quorum'}, durable=True) #type:ignore
    await channel.declare_queue('dlx_queue') #type:ignore

    async def callback(message:pika.IncomingMessage):
        async with message.process():
            body=json.loads(message.body.decode())
            async with SessionLocal() as db: #type:ignore
                if body['user']:
                    user=(await db.execute(select(User).filter(User.name==body['user']))).first()[0] #type:ignore
                    if body['type']=='bid':
                        if not(body['sent']):
                            target=Message(text=f'Вашу ставку в {body['title']} перебили!', user_id=user.id, status='success', created_at=datetime.now())
                            db.add(target)
                            await db.commit()
                            await db.refresh(target)

                        try:
                            logger.info('TG message started')
                            if user.tg_id and user.distribution and TOKEN:
                                await bot.send_message(chat_id=int(user.tg_id), text=f'Вашу ставку в {body['title']} перебили!')
                                logger.info('TG message was sent')
                        except:
                            logger.info('Retry message started')
                            message_rabbitmq=pika.Message(json.dumps({'title':body['title'], 'user':body['user'], 'sent':True, 'id':target.id, 'tg':user.tg_id, 'type':'retry'}).encode())
                            try:
                                await channel.default_exchange.publish(message=message_rabbitmq, routing_key='retry') #type:ignore
                            except (DeliveryError, PublishError) as e: logger.info(f'DeliveryError! ID:{message_rabbitmq.correlation_id}\nReason:{e.reason}')
                    elif body['type']=='alert':
                        if user.distribution and TOKEN and user.tg_id:
                            builder=InlineKeyboardBuilder()
                            builder.button(text='Это не я!', callback_data='not_me')
                            builder.button(text='Это я!', callback_data='its_me')
                            builder.adjust(2)
                            await bot.send_message(chat_id=int(user.tg_id), text=f'Кто-то вошел в ваш аккаунт! Это были вы?\nIP: {body['ip']}\nSession_id: {body['session_id']}', reply_markup=builder.as_markup())
                    elif body['type']=='overtime':
                        result=(await db.execute(text('''
                        select lots.id, lots.title, bids.lot_id, users.id, users.tg_id, users.distribution
                        from lots
                        inner join bids on bids.lot_id=lots.id
                        inner join users on users.id=bids.user_id
                        where lots.id=:lid
                        '''), {'lid':int(body['id'])})).all()
                        data={'title':body['title'], 'data':[], 'type':'overtime'}
                        for i in result:
                            if i[5]:
                                data['data'].append(i[4])
                        message_rabbitmq=pika.Message(json.dumps(data).encode())
                        try:
                            await channel.default_exchange.publish(routing_key='retry_queue', message=message_rabbitmq) #type:ignore
                        except (DeliveryError, PublishError) as e: logger.info(f'DeliveryError! ID:{message_rabbitmq.correlation_id}\nReason:{e.reason}')

    await queue.consume(callback) #type:ignore

    try:
        await asyncio.Future()
    except KeyboardInterrupt:
        return

async def send_tg():
    while True:
        async with SessionLocal() as db: #type:ignore
            result=(await db.execute(text('''
            select lots.title, bids.by, users.id, users.tg_id, users.distribution,lots.contact, lots.id
            from lots
            inner join bids on lots.id=bids.lot_id
            inner join users on bids.user_id=users.id
            where lots.ends_at<CURRENT_TIMESTAMP and lots.sent_tg=FALSE and bids.price=(select MAX(price) from bids where bids.lot_id=lots.id)
            '''))).all()
            ids=[]
            for i in result:
                if i[3] and i[4]:
                    await bot.send_message(chat_id=int(i[3]), text=f'Поздравляем, вы выиграли аукцион {i[0]}!\nНаписать владельцу: {i[5]}')
                    ids.append(i[6])
            if ids:
                await db.execute(update(Lot).where(Lot.id.in_(ids)).values(sent_tg=True))
                await db.commit()
        await asyncio.sleep(60)

async def send_5min_tg():
    while True:
        async with SessionLocal() as db: #type:ignore
            result=(await db.execute(text('''
            select lots.id, lots.title, bids.user_id, bids.lot_id, users.tg_id, users.id, users.distribution
            from lots
            INNER JOIN bids on bids.lot_id=lots.id
            INNER JOIN users on bids.user_id=users.id
            where lots.ends_at - CURRENT_TIMESTAMP < INTERVAL \'5 minutes\' and lots.ends_at>CURRENT_TIMESTAMP and warned=FALSE
            '''))).all()
            data=[]
            for i in result:
                if i[6]:
                    data.append({'title':i[1], 'tg':i[4], 'lot_id':i[0]})
            message_rabbitmq=pika.Message(json.dumps({'type':'alert', 'tasks':json.dumps(data)}).encode())
            try:
                await channel.default_exchange.publish(routing_key='retry_queue', message=message_rabbitmq, mandatory=True) #type:ignore
            except (DeliveryError, PublishError) as e: logger.info(f'DeliveryError! ID:{message_rabbitmq.correlation_id}\nReason:{e.reason}')
        await asyncio.sleep(60)

@app.on_event('startup')
async def startup():
    global channel,connection
    connection=await pika.connect_robust(os.getenv('RABBITMQ_URL',None))
    channel=await connection.channel(publisher_confirms=True)
    await channel.set_qos(prefetch_count=1)
    spawn(main())
    spawn(send_tg())
    spawn(send_5min_tg())
    logger.info('Main worker Started')

@app.get('/')
async def root():
    return {'status':'ok'}
