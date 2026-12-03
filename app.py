import sqlite3
import threading
from flask import Flask, render_template, jsonify, request, abort
paho_mqtt = __import__('paho.mqtt.client', fromlist=['Client'])
from linebot import LineBotApi, WebhookHandler
from linebot.exceptions import InvalidSignatureError
from linebot.models import TextSendMessage, MessageEvent, TextMessage
from datetime import datetime

app = Flask(__name__)

# ตั้งค่า LINE API 
LINE_CHANNEL_ACCESS_TOKEN = "fgFTFsDwKam/qf3t970z5HlVL/qDFaBrV8UNCInn+a+PVEosKrVVFfCtbGNhMHo/B4DlZ9SBlrsWCHwMS7tsJ+SJ4k7s88PY4CdLppvVXEqrp/7QXCKoVjPteBPp5zdcqEBPYJar2NnEDqXBTqjWxQdB04t89/1O/w1cDnyilFU="
LINE_CHANNEL_SECRET = "90fdce8b7258247ce0cdb6d5cb392cc1"
USER_ID = "U4b2bc5cb3d7cdc125e7c151f660e0288"

line_bot_api = LineBotApi(LINE_CHANNEL_ACCESS_TOKEN)
handler = WebhookHandler(LINE_CHANNEL_SECRET)

DB_NAME = "fish_pond.db"
MQTT_BROKER = "localhost"
MQTT_PORT = 1883

# ฟังก์ชันสร้างฐานข้อมูล
def init_db():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS water_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            ph REAL,
            temperature REAL,
            nh3 REAL
        )
    ''')
    conn.commit()
    conn.close()

# สูตรคำนวณแอมโมเนียอิสระ (Emerson's Equation, 1975)
def calculate_emerson_nh3(temp_c, ph, tan_baseline=1.0):
    pk_a = 0.09018 + (2729.92 / (temp_c + 273.15))
    fraction = 1.0 / (10.0 ** (pk_a - ph) + 1.0)
    return tan_baseline * fraction

# MQTT Client สำหรับรับค่าจาก ESP32
mqtt_client = paho_mqtt.Client()

def on_connect(client, userdata, flags, rc):
    print(f"Connected to MQTT Broker with code {rc}")
    client.subscribe("pond/water_quality")

def on_message(client, userdata, msg):
    payload = msg.payload.decode('utf-8')
    print(f"Received MQTT: {payload}")
    try:
        parts = payload.split(',')
        ph = float(parts[0])
        temp = float(parts[1])
        tan = float(parts[2]) if len(parts) > 2 else 1.0
        
        nh3 = calculate_emerson_nh3(temp, ph)
        
        # ดึงเวลาปัจจุบัน (ระบบ Pi ตั้งเป็นเวลาไทยเรียบร้อยแล้ว)
        thai_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        # บันทึกลง SQLite
        conn = sqlite3.connect(DB_NAME)
        cursor = conn.cursor()
        cursor.execute("INSERT INTO water_logs (timestamp, ph, temperature, nh3) VALUES (?, ?, ?, ?)", (thai_time, ph, temp, nh3))
        conn.commit()
        conn.close()
        
        # ตรวจสอบเงื่อนไขวิกฤต (Auto-Control & Alert)
        if nh3 > 0.05:
            # 1. ส่งคำสั่งเปิดกังหันน้ำไปหา ESP32 ผ่าน MQTT ทันที
            mqtt_client.publish("pond/control", "ON")
            
            dashboard_url = "https://unhook-city-pony.ngrok-free.dev"
            # 2. ส่ง LINE แจ้งเตือน
            alert_msg = (
                f"⚠️ วิกฤตแอมโมเนียเกินกำหนด!\n"
                f"• pH: {ph:.2f} | Temp: {temp:.1f}°C\n"
                f"• NH3: {nh3:.4f} mg/L\n"
                f"🤖 ระบบสั่งเปิดกังหันน้ำอัตโนมัติแล้ว!"
                f"📊 ตรวจสอบกราฟสถานะบ่อปลา:\n{dashboard_url}"
            )
            try:
                line_bot_api.push_message(USER_ID, TextSendMessage(text=alert_msg))
                print("LINE Alert Sent Successfully!")
            except Exception as line_err:
                print(f"Failed to send LINE alert: {line_err}")
            
    except Exception as e:
        print(f"Error handling message: {e}")

mqtt_client.on_connect = on_connect
mqtt_client.on_message = on_message

def start_mqtt():
    mqtt_client.connect(MQTT_BROKER, MQTT_PORT, 60)
    mqtt_client.loop_forever()

# --- LINE Webhook Route (ใช้สำหรับดึง User ID ตอนพิมพ์หาบอท) ---
@app.route("/callback", methods=['POST'])
def callback():
    signature = request.headers['X-Line-Signature']
    body = request.get_data(as_text=True)
    try:
        handler.handle(body, signature)
    except InvalidSignatureError:
        abort(400)
    return 'OK'

@handler.add(MessageEvent, message=TextMessage)
def handle_message(event):
    user_id = event.source.user_id
    print(f"\n >>> YOUR LINE USER ID IS: {user_id} <<<\n")
    dashboard_url = "https://unhook-city-pony.ngrok-free.dev"
    reply_text = (
        f"🤖 สวัสดีครับ ระบบตรวจสอบคุณภาพน้ำพร้อมให้บริการ!\n\n"
        f"📊 คุณสามารถคลิกลิงก์ด้านล่างนี้เพื่อเปิดดูหน้าเว็บแดชบอร์ดแบบเรียลไทม์ได้เลยครับ:\n"
        f"{dashboard_url}"
    )
    line_bot_api.reply_message(
        event.reply_token,
        [
            TextSendMessage(text=reply_text),
            TextSendMessage(text=f"User ID ของคุณคือ: {user_id}")
        ]
    )

# --- Flask Web Routes ---
@app.route('/')
def index():
    return render_template('index.html')

# API ส่งข้อมูลให้กราฟบนหน้าเว็บ
@app.route('/api/data')
def get_data():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT timestamp, ph, temperature, nh3 FROM water_logs ORDER BY id DESC LIMIT 20")
    rows = cursor.fetchall()
    conn.close()
    
    data = [{
        "time": row[0],
        "path": row[0],
        "ph": row[1],
        "temp": row[2],
        "nh3": row[3]
    } for row in reversed(rows)]
    
    return jsonify(data)

# API ควบคุมรีเลย์กังหันน้ำจากหน้าเว็บ
@app.route('/control/<action>')
def control_relay(action):
    if action in ['ON', 'OFF']:
        mqtt_client.publish("pond/control", action)
        return jsonify({"status": "success", "action": action})
    return jsonify({"status": "error", "message": "Invalid action"}), 400

if __name__ == '__main__':
    init_db()
    # รัน MQTT ใน Background Thread เพื่อไม่ให้บล็อกเว็บเซิร์ฟเวอร์
    mqtt_thread = threading.Thread(target=start_mqtt)
    mqtt_thread.daemon = True
    mqtt_thread.start()
    
    # รัน Flask Web Server
    app.run(host='0.0.0.0', port=5000, debug=False)
