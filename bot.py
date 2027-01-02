from aiogram import Bot,Dispatcher,types,F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import Command
from database import SessionLocal
from sqlalchemy import select,text
from models import User,Lot
from datetime import timedelta
from auth import create_token
import bcrypt
from fastapi import FastAPI
import asyncio
import os
from aiogram.utils.keyboard import InlineKeyboardBuilder
from logger import logger
from tasks.tasks import manager,r
import bcrypt
import httpx
import json

connection=None
channel=None

app=FastAPI()

class Form(StatesGroup):
    waiting_for_login = State()
    waiting_for_password = State()
    wait_for_new_password=State()
    wait_for_new_bid=State()

Token=os.getenv('TOKEN', '')

background_tasks = set()

def spawn(coro):
    t = asyncio.create_task(coro)
    background_tasks.add(t)
    t.add_done_callback(background_tasks.discard)
    return t

async def get_key(name:str):
    cursor=0
    while True:
        cursor, keys= await r.scan(cursor=cursor, match=name, count=100)
        if keys:
            return keys[0]
        if cursor==0:
            break

async def get_user_tg(call,state, name):
    async with SessionLocal() as db: #type:ignore
        result=(await db.execute(select(User).filter(User.name==name))).first()
        if not(result):
            return None
        user=result[0]
        return user

bot=Bot(token=Token)
dp=Dispatcher()

@dp.message(Command('start'))
async def start(message:types.Message, state:FSMContext):
    data=await state.get_data()
    user=data.get('user')
    builder=InlineKeyboardBuilder()
    if user:
        builder.button(text='Настройки', callback_data='settings')
        builder.button(text='Восстановить лоты', callback_data='return_lot')
        builder.button(text='Активные лоты', callback_data='my_lots')
        builder.button(text='Сделать ставку', callback_data='make_bid')
        builder.adjust(1)
        await message.answer(f'''
        Здравствуйте, {user}!
        ''', reply_markup=builder.as_markup())
        return
    else:
        await message.answer('Введите логин')
        await state.set_state(Form.waiting_for_login)

@dp.message(Form.waiting_for_login)
async def wait_password(message:types.Message, state:FSMContext):
    login=message.text
    await state.update_data(login=login)
    await message.answer('Введите пароль')
    await state.set_state(Form.waiting_for_password)

@dp.message(Form.waiting_for_password)
async def authorization(message:types.Message, state:FSMContext):
    data=await state.get_data()
    login=data.get('login')
    if login and message.text:
        async with SessionLocal() as db: #type:ignore
            result=(await db.execute(select(User).filter(User.name==login))).first()
            if not(result):
                await message.answer('Неправильный логин или пароль')
                return
            user=result[0]
            if not(bcrypt.checkpw(message.text.encode(), user.password.encode())):
                await message.answer('Неправильный логин или пароль')
                return
            await state.update_data(user=user.name)
            user.tg_id=str(message.from_user.id) #type:ignore
            await db.commit()
            await message.answer('Авторизация прошла успешно!\nВведите /start, чтобы продолжить')
            await state.set_state(None)
            return
    else:
        await message.answer('Введите /start, чтобы продолжить')
        return

@dp.callback_query(F.data=='settings')
async def settings(call: types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if name:
        builder=InlineKeyboardBuilder()
        user=await get_user_tg(call,state, name)
        if not(user):
            await call.message.answer('Произошла ошибка')#type:ignore
            await state.clear()
            return
        builder.button(text=f'{'Включить' if not(user.distribution) else 'Отключить'} рассылку', callback_data='distribution') 
        builder.button(text=f'{'Включить' if not(user.fa2) else 'Отключить'} двойную аутентификацию', callback_data='auth_setting') 
        await call.message.answer('Настройки', reply_markup=builder.as_markup())#type:ignore
        return
    else:
        await call.message.answer('Введите /start, чтобы продолжить')#type:ignore
        return

@dp.callback_query(F.data=='distribution')
async def distribution_setting(call: types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if name:
        builder=InlineKeyboardBuilder()
        async with SessionLocal() as db: #type:ignore
            user=await get_user_tg(call,state,name)
            if not(user):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            if user.distribution==False:
                user.distribution=True
            else:
                user.distribution=False
            await db.commit()
            await call.message.answer('Успешно! Настройки изменены')#type:ignore
            return

@dp.callback_query(F.data=='auth_setting')
async def auth_setting(call: types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if name:
        builder=InlineKeyboardBuilder()
        async with SessionLocal() as db: #type:ignore
            user=await get_user_tg(call,state,name)
            if not(user):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            if user.fa2==False:
                user.fa2=True
            else:
                user.fa2=False
            await db.commit()
            await call.message.answer('Успешно! Настройки изменены')#type:ignore
            return

@dp.callback_query(F.data=='not_me')
async def not_me_security(call: types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if name and call.message:
        async with SessionLocal() as db: #type:ignore
            user=await get_user_tg(state,call,name)
            if not(user):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            session_id=call.message.text.split('Session_id:')[1].strip() #type: ignore
            await r.publish('auth_ws', json.dumps({'id':session_id, 'type':'decline'}))
            user.token_version+=1
            await db.commit()
            await bot.delete_message(chat_id=call.message.chat.id, message_id=call.message.message_id)
            await call.message.answer('Успешно! Для предотвращения подобных ситуаций, введите новый пароль') #type:ignore
            await state.set_state(Form.wait_for_new_password)

@dp.message(Form.wait_for_new_password)
async def update_password(message:types.Message, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if name and message.text:
        async with SessionLocal() as db: #type:ignore
            result=(await db.execute(select(User).filter(User.name==name))).first()
            if not(result):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            user=result[0]
            if bcrypt.checkpw(message.text.encode(), user.password.encode()):
                await message.answer('Пароль должен отличаться! Введите новый')
                await state.set_state(None)
                await state.set_state(Form.wait_for_new_password)
            user.password=(bcrypt.hashpw(message.text.encode(), bcrypt.gensalt())).decode()
            await db.commit()
            await message.answer('Успешно! Ваш аккаунт под защитой!')
            await state.set_state(None)
            return

@dp.callback_query(F.data=='its_me')
async def its_me_security(call:types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if call.message:
        async with SessionLocal() as db: #type:ignore
            user=await get_user_tg(call,state, name)
            if not(user):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
        session_id=call.message.text.split('Session_id:')[1].strip() #type:ignore
        await call.message.answer('Отлично! Рекомендуем не отключать рассылку')
        await r.setex(f'2fa_confirmed:{session_id}', 300, user.id)
        await r.publish('auth_ws', json.dumps({'id':session_id, 'type':'access'}))
        await bot.delete_message(chat_id=call.message.chat.id, message_id=call.message.message_id)
    return

@dp.callback_query(F.data=='return_lot')
async def return_lot_menu(call:types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if call.message:
        async with SessionLocal() as db: #type:ignore
            user=await get_user_tg(call,state, name)
            if not(user):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            all_lots=(await db.execute(select(Lot).filter(Lot.user_id==user.id, Lot.deleted_at!=None))).all()
            builder=InlineKeyboardBuilder()
            if not(all_lots):
                await call.message.answer('У вас нет удаленных лотов!')
                return
            for i in all_lots:
                lot=i[0]
                builder.button(text=f'{lot.title}', callback_data=f'return_lot:{lot.id}')
            builder.adjust(2)
            await call.message.answer('Выберите из списка', reply_markup=builder.as_markup())
            return

@dp.callback_query(F.data.startswith('return_lot:'))
async def return_lot(call:types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    id=int(call.data.split(':')[1])#type:ignore
    if call.message:
        async with SessionLocal() as db: #type:ignore
            user=await get_user_tg(call,state, name)
            if not(user):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            result=(await db.execute(select(Lot).filter(Lot.id==id))).first()
            if not(result): 
                await call.message.answer('Такого лота у вас нет')
                return
            lot=result[0]
            if lot.user_id!=user.id:
                await call.message.answer('Такого лота у вас нет')
                return
            lot.deleted_at=None
            await db.commit()
            await call.message.answer(f'Лот {lot.title} успешно восстановлен')
            return

@dp.message(Command('logout'))
async def logout(message:types.Message, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if name:
        async with SessionLocal() as db: #type:ignore
            result=(await db.execute(select(User).filter(User.name==name))).first()
            if not(result):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            user=result[0]
            user.tg_id=None
            await db.commit() 
            await message.answer('Вы вышли из аккаунта. Введите /start, чтобы продолжить')

@dp.callback_query(F.data=='my_lots')
async def my_lots_list(call:types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if call.message:
        async with SessionLocal() as db: #type:ignore
            user=await get_user_tg(call,state, name)
            if not(user):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            result=(await db.execute(select(Lot).filter(Lot.user_id==user.id))).all()
            if not result:
                await call.message.answer('У вас нет лотов!')
            builder=InlineKeyboardBuilder()
            for i in result:
                lot=i[0]
                builder.button(text=f'{lot.title}', callback_data=f'delete_lot_tg_ask:{lot.id}')
            await call.message.answer('Выберите лот, который хотите УДАЛИТЬ', reply_markup=builder.as_markup())
            return 

@dp.callback_query(F.data.startswith('delete_lot_tg_ask:'))
async def delete_lot_ask(call:types.CallbackQuery, state:FSMContext):
    ids=call.data.split(':')[1] #type:ignore
    builder=InlineKeyboardBuilder()
    builder.button(text='Да', callback_data=f'delete_lot_tg:{ids}')
    builder.button(text='Нет', callback_data='delete_lot_tg_not')
    builder.adjust(2)
    return

@dp.callback_query(F.data.startswith('delete_lot_tg:'))
async def delete_lot(call:types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if call.message:
        async with SessionLocal() as db: #type:ignore
            user=await get_user_tg(call,state, name)
            if not(user):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            ids=call.data.split(':')[1] #type:ignore
            result=(await db.execute(select(Lot).filter(Lot.id==int(ids)))).first() 
            if not result:
                await call.message.answer('Такого лота нет!')
                return
            lot=result[0]
            if lot.user_id!=user.id or lot.deleted_at:
                await call.message.answer('Произошла ошибка!')
                return
            await db.delete(lot)
            await db.commit()
            await call.message.answer('Успешно!')
            return
            
@dp.callback_query(F.data=='bid_lot')
async def bid_lot_list(call:types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if call.message:
        async with SessionLocal() as db: #type:ignore
            user=await get_user_tg(call,state, name)
            if not(user):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            result=(await db.execute(text('''
            select lots.id, lots.title, bids.id, users.id
            from lots
            join bids on lots.id=bids.lot_id
            join users on users.id=bids.user_id
            '''))).all()
            if not(result):
                await call.message.answer('У вас нет таких лотов!')
                return
            builder=InlineKeyboardBuilder()
            for i in result:
                builder.button(text=f'{i[1]}', callback_data=f'make_bid:{i[0]}')
            builder.adjust(2)
            await call.message.answer('Выбрите из списка', reply_markup=builder.as_markup())
            return

@dp.callback_query(F.data.startswith('make_bid:'))
async def make_bid(call:types.CallbackQuery, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if call.message:
        async with SessionLocal() as db: #type:ignore
            user=await get_user_tg(call,state, name)
            if not(user):
                await call.message.answer('Произошла ошибка')#type:ignore
                await state.clear()
                return
            await r.set(f'make_bid_tg:{user.name}:{call.data.split(':')[1]}',f'{call.data.split(':')[1]}') #type:ignore
            await state.set_state(Form.wait_for_new_bid)

@dp.message(Form.wait_for_new_bid)
async def get_bid(message:types.Message, state:FSMContext):
    data=await state.get_data()
    name=data.get('user')
    if message.text:
        if message.text.isalpha():
            await message.answer('Введены некоректные значения')
            return
        async with SessionLocal() as db: #type:ignore
            result=(await db.execute(select(User).filter(User.name==name))).first()
            if not(result):
                await message.answer('Произошла ошибка')
                await state.clear()
                return
            user=result[0]
            ids=await get_key(f'make_bid_tg:{user.name}:')
            if not ids:
                await message.answer('Произошла ошибка')
                return
            lot_id=await r.get(ids) #type:ignore
            result1=(await db.execute(select(Lot).filter(Lot.id==int(lot_id)))).first() #type:ignore
            if not result1:
                await message.answer('Такого лота нет!')
                return
            lot=result1[0]
            if int(message.text)<=lot.price+10:
                await message.answer('Ставка дожна быть больше 10 единиц текущей цены')
                return
            async with httpx.AsyncClient() as client:
                response=await client.post(f'/lots/{lot_id}/bid', data={'amount':int(message.text)}, cookies={'access_token':create_token(user.name,timedelta(minutes=30), user.token_version)})
            if response.status_code!=200:
                await message.answer(f'Произошла ошибка: {response.json()}')
            else:
                await message.answer('Успешно!')
                await state.set_state(None)
                return

@app.on_event('startup')
async def startup():
    logger.info('started TG bot')
    await bot.delete_webhook(drop_pending_updates=True)
    spawn(dp.start_polling(bot))

@app.get('/')
async def root():
    return {'status':'ok'}