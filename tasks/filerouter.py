from fastapi.routing import APIRouter
from fastapi.responses import FileResponse
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials
from logger import logger
from auth import security
from typing import Optional

file_router=APIRouter()

@file_router.get('/')
async def login():
    return FileResponse('templates/login.html')

@file_router.get('/register')
async def register():
    return FileResponse('templates/register.html')

@file_router.get('/mainpage')
async def mainpage():
    return FileResponse('templates/mainpage.html')

@file_router.get('/mail')
async def mail():
    return FileResponse('templates/messages.html')

@file_router.get('/2fa')
async def fa2():
    logger.info('New 2fa confirm need')
    return FileResponse('templates/2fa.html')

@file_router.get('/api/me')
async def api_me(token:Optional[HTTPAuthorizationCredentials]=Depends(security)):
    if token:
        return {'token':token.credentials}
    else:
        return {'token':'None'}