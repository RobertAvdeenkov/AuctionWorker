import aio_pika as pika
from fastapi import FastAPI
import os
from logger import logger
import asyncio
import json
from models import Lot,Bid
from database import SessionLocal
from sqlalchemy import text,delete
from aiogram import Bot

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
    queue=await channel.declare_queue('dlx_queue') #type:ignore
    await channel.declare_queue('retry_queue', arguments={'x-message-ttl': 30000, 'x-dead-letter-exchange': '', 'x-dead-letter-routing-key': 'sites', 'x-queue-type':'quorum'}, durable=True)  #type:ignore

    async def callback(message:pika.IncomingMessage):
        async with message.process():
            body=json.loads(message.body.decode())
            async with SessionLocal() as db: #type:ignore
                await db.execute(text(f'''
                UPDATE messages set status=\'Failed\' where id={int(body['id'])}'
                '''))
                await db.commit()

    await queue.consume(callback) #type:ignore

    try:
        await asyncio.Future()
    except KeyboardInterrupt:
        return

async def send_deleted_lot():
    while True:
        async with SessionLocal() as db: #type:ignore
            result=(await db.execute(text('''
            select lots.id, lots.title, users.id, users.tg_id, users.distribution
            from lots
            inner join users on users.id = lots.user_id
            where lots.deleted_at < now() - interval '30 days'
            '''))).all()
            all_ids=[i[0] for i in result]
            if all_ids:
                await db.execute(delete(Lot).where(Lot.id.in_(all_ids)))
                await db.execute(delete(Bid).where(Bid.lot_id.in_(all_ids)))
                await db.commit()
                for i in result:
                    if i[4] and TOKEN:
                        try:
                            await bot.send_message(chat_id=i[3], text=f'Ваш лот {i[1]} был полностью удален')
                        except Exception as e:
                            logger.info(f'notify {i[3]} error: {e}')
        await asyncio.sleep(86400)

@app.on_event('startup')
async def startup():
    global channel,connection
    connection=await pika.connect_robust(os.getenv('RABBITMQ_URL',None))
    channel=await connection.channel(publisher_confirms=True)
    await channel.set_qos(prefetch_count=1)
    spawn(main())
    logger.info('DLX worker Started')

@app.get('/')
async def root():
    return {'status':'ok'}