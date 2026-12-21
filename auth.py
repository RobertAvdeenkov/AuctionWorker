from jose import jwt,JWTError,ExpiredSignatureError
from fastapi.security import HTTPBearer
from database import SessionLocal
import os
from sqlalchemy import select
from fastapi import HTTPException
from datetime import datetime
from models import User
from logger import logger

SECRET=os.getenv('SECRET')
ALGORITHM=os.getenv('ALGORITHM')
security=HTTPBearer()

def create_token(user:str,timedelta, u):
    payload={
        'sub':user,
        'exp':datetime.utcnow()+timedelta,
        'version':str(u)
    }
    return jwt.encode(payload,SECRET,ALGORITHM) #type:ignore

async def get_by_token(token:str, dbs, request_id=None):
    if request_id:logger.info(f'get_by_token request_id: {request_id}')
    try:
        data=jwt.decode(token,SECRET,algorithms=[ALGORITHM]) #type:ignore
        result=(await dbs.execute(select(User).filter(User.name==data['sub']))).first()
        if not result: raise HTTPException(404,'Такого пользователя нет')
        return result[0]
    except ExpiredSignatureError:
        raise HTTPException(401,'Токен протух!')
    except JWTError:
        raise HTTPException(401,'Неправильный токен!')
    
async def token_check(token:str, version):
    try:
        data=jwt.decode(token,SECRET,algorithms=[ALGORITHM]) #type:ignore
        if int(data['version'])!=version:
            raise HTTPException(401,'Неправильный токен')
    except ExpiredSignatureError:
        raise HTTPException(401,'Токен протух!')
    except JWTError:
        raise HTTPException(401,'Неправильный токен!')