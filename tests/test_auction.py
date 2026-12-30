import pytest_asyncio
from main import app
from database import get_db
from sqlalchemy.orm import sessionmaker
from sqlalchemy.ext.asyncio import AsyncSession,create_async_engine
from fastapi.testclient import TestClient
import httpx
from sqlalchemy import delete,create_engine,select
from models import User,Base, Lot, Bid
from auth import create_token
from datetime import timedelta
from tasks.tasks import r
import secrets

client=TestClient(app)

async def fetch(endpoint, method, cookies=None, data=None, json=False, jsondata=None, headers=None):
    transport=httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url='http://127.0.0.1') as client:
        if method=='get':
            response=await client.get(endpoint, cookies=cookies if cookies else {}, headers=headers if headers else {})
            return response.status_code if not(json) else (response.status_code, response.json(), response.headers)
        elif method=='post':
            response=await client.post(endpoint, cookies=cookies if cookies else {}, data=data if data else {}, json=jsondata if jsondata else {}, headers=headers if headers else {})
            return response.status_code if not(json) else (response.status_code, response.json(), response.headers)
        elif method=='delete':
            response=await client.delete(endpoint, cookies=cookies if cookies else {}, headers=headers if headers else {})
            return response.status_code if not(json) else (response.status_code, response.json(), response.headers)
        elif method=='patch':
            response=await client.patch(endpoint, cookies=cookies if cookies else {}, headers=headers if headers else {}, data=data if data else {}, json=jsondata if jsondata else {})
            return response.status_code if not(json) else (response.status_code, response.json(), response.headers)

engine=create_async_engine('sqlite+aiosqlite:///test_auction.db')
sync_engine=create_engine('sqlite:///test_auction.db')
TestSession=sessionmaker(engine, class_=AsyncSession, expire_on_commit=False) #type:ignore
Base.metadata.create_all(sync_engine)

async def get_overr_db():
    async with TestSession() as db: #type:ignore
        try:
            yield db
        finally:
            await db.close()

app.dependency_overrides[get_db]=get_overr_db

@pytest_asyncio.fixture
async def db():
    async with TestSession() as db: #type:ignore
        try:
            yield db
        finally:
            await db.close()

@pytest_asyncio.fixture(autouse=True)
async def clean_db(db):
    try:
        await db.execute(delete(User))
        await db.execute(delete(Lot))
        await db.execute(delete(Bid))
        await db.commit()
    finally:
        await db.close()

@pytest_asyncio.fixture(autouse=True)
async def clean_redis():
    yield
    if r:
        await r.connection_pool.disconnect()

async def test_reg():
    response=await fetch('/reg','post',data={'name':'test','password':'123'})
    assert response==303

async def test_wrong_reg():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/reg','post',data={'name':'test','password':'1234'})
    assert response==409

async def test_login():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/login','post',data={'name':'test','password':'123'})
    assert response==303

async def test_wrong_login():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/login','post',data={'name':'test','password':'1234'})
    assert response==401

async def test_health():
    response=await fetch('/health','get')
    assert response==200 #type:ignore

async def test_add_lot():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    assert response==200

async def test_delete_lot():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/lots/1', 'delete', cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    assert response==200

async def test_delete_lot_not_found():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/lots/100', 'delete', cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    assert response==404

async def test_delete_lot_forbidden():
    await fetch('/reg','post',data={'name':'new','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/lots/1', 'delete', cookies={'access_token':create_token('new',timedelta(hours=1),1)})
    assert response==404

async def test_delete_deleted_lot():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    await fetch('/lots/1', 'delete', cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/lots/1', 'delete', cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    assert response==400

async def test_load_lots():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/lots','get', cookies={'access_token':create_token('test', timedelta(hours=1),1)})
    assert response==200

async def test_load_win_lots():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/winlots', 'get',cookies={'access_token':create_token('test', timedelta(hours=1),1)})
    assert response==200

async def test_bids():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/reg','post',data={'name':'new','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/lots/1/bid', 'post', cookies={'access_token':create_token('test', timedelta(hours=1),1)}, jsondata={'amount':'1200'}, headers={'Idenpotincy-key':secrets.token_hex(16)})
    assert response==200

async def test_bids_same_token():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/reg','post',data={'name':'new','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    await fetch('/lots/1/bid', 'post', cookies={'access_token':create_token('new', timedelta(hours=1),1)}, jsondata={'amount':'1200'}, json=True, headers={'Idenpotincy-key':'123'})
    response=await fetch('/lots/1/bid', 'post', cookies={'access_token':create_token('new', timedelta(hours=1),1)}, jsondata={'amount':'1200'}, headers={'Idenpotincy-key':'123'})
    assert response==409

async def test_bids_deleted_lot():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/reg','post',data={'name':'new','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    await fetch('/lots/1','delete', cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/lots/1/bid', 'post', cookies={'access_token':create_token('new', timedelta(hours=1),1)}, jsondata={'amount':'1200'}, headers={'Idenpotincy-key':secrets.token_hex(16)})
    assert response==410

async def test_rename_lot():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/rename/1', 'patch', cookies={'access_token':create_token('test',timedelta(hours=1),1)}, jsondata={'new_name':'test2'})
    assert response==200

async def test_rename_lot_not_found():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/rename/1', 'patch', cookies={'access_token':create_token('test',timedelta(hours=1),1)}, jsondata={'new_name':'test2'},json=True)
    assert response[1]['detail']=='Такого лота нет!' #type:ignore

async def test_rename_lot_forbidden():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/reg','post',data={'name':'new','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/rename/1', 'patch', cookies={'access_token':create_token('new',timedelta(hours=1),1)}, jsondata={'new_name':'test2'},json=True)
    assert response[1]['detail']=='Этот лот не принадлежит Вам!' #type:ignore

async def test_restore_lot():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    await fetch('/lots/1', 'delete', cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/restore/1','patch', cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    assert response==200

async def test_restore_non_deleted_lot():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/restore/1','patch', cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    assert response==400

async def test_restore_lot_forbidden():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/reg','post',data={'name':'new','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/restore/1', 'patch', cookies={'access_token':create_token('new',timedelta(hours=1),1)}, json=True)
    assert response[1]['detail']=='Этот лот не принадлежит Вам!' #type:ignore

async def test_rename_lot_deleted():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    await fetch('/lots','post', jsondata={'title':'test','price':'100','ends_at':'2026-12-31T21:20','contact':'123'}, cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    await fetch('/lots/1','delete', cookies={'access_token':create_token('test',timedelta(hours=1),1)})
    response=await fetch('/rename/1', 'patch', cookies={'access_token':create_token('test',timedelta(hours=1),1)}, jsondata={'new_name':'test2'},json=True)
    assert response[1]['detail']=='Лот был удален' #type:ignore

async def test_confirm():
    await r.setex(f'fa_confirmed:123', 60, 1)
    response=await fetch(f'/confirm?session_id=123', 'get')
    assert response==303

async def test_wrong_confirm():
    response=await fetch(f'/confirm?session_id=invalid', 'get')
    assert response==303

async def test_logout():
    response=await fetch('/logout','get')
    assert response==303

async def test_refresh():
    token=create_token('test',timedelta=timedelta(milliseconds=0), u=1)
    refresh=create_token('test',timedelta=timedelta(days=30), u=1)
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/api/login','post',data={'name':'test','password':'123'}, json=True)
    response1=await fetch('/refresh', 'post', cookies={'refresh_token':response[1]['refresh_token']}, json=True) #type:ignore
    assert response1[0]==200 #type:ignore
    assert response1[2]['x-request-id']!='test123' #type:ignore

async def test_refresh_custom_header():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/api/login','post',data={'name':'test','password':'123'}, json=True)
    response1=await fetch('/refresh', 'post', cookies={'refresh_token':response[1]['refresh_token']}, json=True, headers={'x-request-id':'test123'}) #type:ignore
    assert response1[0]==200 #type:ignore
    assert response1[2]['x-request-id']=='test123' #type:ignore

async def test_refresh_wrong():
    response1=await fetch('/refresh', 'post', cookies={'refresh_token':'wrong'})
    assert response1==401

async def test_refresh_expired_token():
    token=create_token('test',timedelta=timedelta(seconds=-100), u=1)
    await fetch('/reg','post',data={'name':'test','password':'123'})
    async with TestSession() as db: #type:ignore
        user=(await db.execute(select(User).filter(User.name=='test'))).first()[0]
        user.refresh_token=token
        await db.commit()
    response=await fetch('/refresh','post', cookies={'refresh_token':token}, json=True)
    assert response[1]['detail']=='Токен протух!' #type:ignore

async def test_api_me():
    token=create_token('ed', timedelta=timedelta(minutes=30), u=1)
    response=await fetch('/api/me','get', headers={'Authorization':f'Bearer {token}'}, json=True)
    assert response[1]!='None' #type:ignore

async def test_api_me_wrong():
    response=await fetch('/api/me','get', json=True)
    assert response[1]['detail']=='Not authenticated' #type:ignore

async def test_api_login():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/api/login','post',data={'name':'test','password':'123'}, json=True)
    assert response[1]['access_token'] #type:ignore

async def test_api_login_wrong():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    response=await fetch('/api/login','post',data={'name':'test','password':'1234'})
    assert response==401

async def test_api_login_forbidden():
    await fetch('/reg','post',data={'name':'test','password':'123'})
    async with TestSession() as db: #type:ignore
        user=(await db.execute(select(User).filter(User.name=='test'))).first()[0] #type:ignore
        user.fa2=True
        await db.commit()
    response=await fetch('/api/login','post',data={'name':'test','password':'123'})
    assert response==403