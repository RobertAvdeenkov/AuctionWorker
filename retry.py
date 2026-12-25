import aio_pika as pika
from fastapi import FastAPI
import os
from logger import logger
import asyncio
import json
from tasks.tasks import r
from aiogram import Bot
from database import SessionLocal
from sqlalchemy import update
from models import Lot
from aio_pika.exceptions import DeliveryError, PublishError

app=FastAPI()

connection=None
channel=None
TOKEN=os.getenv('TOKEN')
if TOKEN:
    bot=Bot(token=TOKEN)

background_tasks = set()

def spawn(coro):
    t = asyncio.create_task(coro)
    background_tasks.add(t)
    t.add_done_callback(background_tasks.discard)
    return t

async def main():
    queue=await channel.declare_queue('retry_queue', arguments={'x-message-ttl': 30000, 'x-dead-letter-exchange': '', 'x-dead-letter-routing-key': 'sites', 'x-queue-type':'quorum'}, durable=True) #type:ignore
    main_queue=await channel.declare_queue('main_queue') #type:ignore
    dlx_queue=await channel.declare_queue('dlx_queue') #type:ignore

    async def callback(message:pika.IncomingMessage):
        async with message.process():
            body=json.loads(message.body.decode())
            if body['type']=='retry':
                count=await r.get(f'{body['id']}:tg:message')
                if count: count=int(count)+1
                else: count=1
                if count>3:
                    message_rabbitmq=pika.Message(json.dumps({'id':body['id']}).encode())
                    try:
                        await channel.default_exchange.publish(message=message_rabbitmq, routing_key='dlx_queue') #type:ignore
                    except (DeliveryError, PublishError) as e: logger.info(f'DeliveryError! ID:{message_rabbitmq.correlation_id}\nReason:{e.reason}')
                try:
                    await bot.send_message(chat_id=int(body['tg']), text=f'Вашу ставку в {body['title']} перебили!')
                    await r.delete(f'{body['id']}:tg:message')
                except:
                    await r.set((f'{body['id']}:tg:message'), count)
                    message_rabbitmq=pika.Message(json.dumps({'tg':body['tg'], 'id':body['id'], 'title':body['title'], 'type':'retry'}).encode())
                    try:
                        await channel.default_exchange.publish(routing_key='retry', message=message_rabbitmq) #type:ignore 
                    except (DeliveryError, PublishError) as e: logger.info(f'DeliveryError! ID:{message_rabbitmq.correlation_id}\nReason:{e.reason}')
            elif body['type']=='alert':
                data=json.loads(body['tasks'])
                ids=[]
                for i in data:
                    await bot.send_message(chat_id=int(i['tg']), text=f'Лот {i['title']} скоро закрывается!\nУспейте сделать ставку')
                    ids.append(int(i['lot_id']))
                if ids:
                    async with SessionLocal() as db: #type:ignore
                        await db.execute(update(Lot).where(Lot.id.in_(ids)).values(warned=True))
                        await db.commit()
            elif body['type']=='overtime':
                data=body['data']
                for i in data:
                    await bot.send_message(chat_id=int(i), text=f'Внимание!\nЛот {body['title']} вот-вот закончится!\nОн был продлен на 5 минут')
    await queue.consume(callback) #type:ignore

    try:
        await asyncio.Future()
    except KeyboardInterrupt:
        return

@app.on_event('startup')
async def startup():
    global channel,connection
    connection=await pika.connect_robust(os.getenv('RABBITMQ_URL',None))
    channel=await connection.channel(publisher_confirms=True)
    await channel.set_qos(prefetch_count=1)
    spawn(main())
    logger.info('Retry worker Started')

@app.get('/')
async def root():
    return {'status':'ok'}
