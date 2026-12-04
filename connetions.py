from fastapi import WebSocket
import json
from logger import logger
from prometheus_client import Gauge

WS_CONNECTION_COUNTER=Gauge('ws_counter','Websockets connection counter')
WS_BIDS_COUNTER=Gauge('ws_bids','Webssocket bids counter')

class ConnectionManager:
    def __init__(self):
        self.connections: list[WebSocket] = []
        self.authentication: list[WebSocket] = []

    async def connect(self, websocket):
        await websocket.accept()
        self.connections.append(websocket)
        WS_CONNECTION_COUNTER.inc()

    async def auth_connect(self, websocket):
        await websocket.accept()
        self.authentication.append(websocket)

    async def disconnect(self,websocket):
        try:
            if websocket in self.connections: self.connections.remove(websocket)
            await websocket.close()
        finally:
            logger.info(f'{websocket} disconnected')
            WS_CONNECTION_COUNTER.dec()

    async def broadcast(self, data):
        for i in self.connections:
            await i.send_text(json.dumps(data))
        WS_BIDS_COUNTER.inc()

    async def authsend(self, data):
        for i in self.authentication:
            await i.send_text(json.dumps(data))

    async def auth_disconnect(self,websocket):
        try:
            if websocket in self.authentication: self.authentication.remove(websocket)
            await websocket.close()
        finally:
            logger.info(f'{websocket} disconnected')

        

    