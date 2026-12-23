"""MQTT operator interface (Req. X). The gateway logs in to Mosquitto as user 'gateway', listens on
s7/op/cmd and publishes acks, retained status and events (topics: docs/messages.md section 9).
paho runs in its own thread; every incoming message is handed to the asyncio loop before use."""
import json

import paho.mqtt.client as mqtt

T_CMD, T_ACK = "s7/op/cmd", "s7/op/ack"
T_STATUS, T_ONLINE, T_EVENT = "s7/gw/status", "s7/gw/online", "s7/gw/event"


class MqttBridge:
    def __init__(self, loop, log, operator, host, port, user, password):
        self.loop, self.log, self.op = loop, log, operator
        self.host, self.port = host, port
        self.connected = False
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="s7-gateway", protocol=mqtt.MQTTv311)
        c.username_pw_set(user, password)
        c.will_set(T_ONLINE, "offline", qos=1, retain=True)   # broker publishes this if we vanish
        c.on_connect, c.on_disconnect, c.on_message = self._on_connect, self._on_disconnect, self._on_message
        c.reconnect_delay_set(1, 5)
        self.c = c

    def start(self):
        self.c.connect_async(self.host, self.port, keepalive=10)
        self.c.loop_start()

    def stop(self):
        try:
            if self.connected:
                self.c.publish(T_ONLINE, "offline", qos=1, retain=True).wait_for_publish(1.0)
        except Exception:
            pass
        self.c.disconnect()
        self.c.loop_stop()

    # ---- paho thread: only hand over to the asyncio loop ----
    def _on_connect(self, c, userdata, flags, rc, props=None):
        if rc.is_failure:
            self.loop.call_soon_threadsafe(self.log.say, f"MQTT: broker refused the gateway login ({rc})")
            return
        self.connected = True
        c.subscribe(T_CMD, qos=1)
        c.publish(T_ONLINE, "online", qos=1, retain=True)
        self.loop.call_soon_threadsafe(self.log.say, f"MQTT: connected to {self.host}:{self.port}, listening on {T_CMD}")

    def _on_disconnect(self, c, userdata, flags, rc, props=None):
        self.connected = False
        self.loop.call_soon_threadsafe(self.log.say, f"MQTT: disconnected from broker ({rc})")

    def _on_message(self, c, userdata, m):
        if m.topic == T_CMD:
            self.loop.call_soon_threadsafe(self.loop.create_task, self._handle(m.payload))

    # ---- asyncio loop ----
    async def _handle(self, payload):
        ack = await self.op.handle_mqtt(payload)
        self.c.publish(T_ACK, json.dumps(ack, separators=(",", ":")), qos=1)

    def publish_status(self, status):
        self.c.publish(T_STATUS, json.dumps(status, separators=(",", ":")), qos=1, retain=True)

    def publish_event(self, ev):
        self.c.publish(T_EVENT, json.dumps(ev, separators=(",", ":")), qos=0)
