# คู่มือเชื่อม Gemini Web เข้ากับ Endeavor Hands บน Mac

เชื่อมแอป Gemini (บัญชี Google ส่วนตัว) ให้ใช้ `server.py` ตัวเดียวกับที่ ChatGPT ใช้ ผ่าน gateway ใน
[`gateway/`](../gateway/README.md) ทำครั้งเดียว (ขั้นที่ 1-4) แล้วใช้ซ้ำด้วยขั้นที่ 5 (เปิด/ปิด)
ส่วนนี้เป็น **ทางเลือก** เส้นทาง ChatGPT ใน [CHATGPT_SETUP_TH.md](CHATGPT_SETUP_TH.md) ไม่เปลี่ยนและไม่เกี่ยวกัน

> ⚠️ **ต่างจากเส้นทาง ChatGPT:** ChatGPT เชื่อมแบบขาออกอย่างเดียว ไม่มี URL สาธารณะ แต่เส้นทางนี้ **เปิด URL บนโดเมนของคุณสู่อินเทอร์เน็ต**
> เปิดครบทุก tool (bash, python_exec, edit, write_file, computer ...) ใครถือ OAuth token ได้ = มีอำนาจกับ Mac เครื่องนี้เท่า ChatGPT
> เปิดเฉพาะตอนใช้ แล้วปิดทันทีด้วย `./stack_stop.sh` (ออกจากอินเทอร์เน็ตทันที)

## ภาพรวม

```text
Gemini --HTTPS+OAuth--> Cloudflare Tunnel (endeavor-hands) --> oauth_gateway.py  127.0.0.1:8780
                                                                      ^ WebSocket ขาออกจาก Mac
                                                               relay_client.py --stdio--> ../server.py (Hands อีกหนึ่ง instance)
```

## สิ่งที่ต้องมีก่อน

- ติดตั้ง Endeavor Hands แล้ว (`bash install_library/install.sh` สร้าง `.venv`)
- แพ็กเกจ Python เพิ่มหนึ่งตัวใน venv นั้น (ที่เหลือ gateway ใช้ของที่ Hands มีอยู่แล้ว):

  ```bash
  .venv/bin/python -m pip install "fastapi>=0.115"
  ```

- โดเมนที่อยู่ใน Cloudflare ของคุณ (ตัวอย่างใช้ `example.com`) และ `cloudflared` (`brew install cloudflared`)
- ล็อกอิน Cloudflare ครั้งแรก: `cloudflared tunnel login`
- **เทอร์มินัลจริง** (Terminal.app / เทอร์มินัลใน IDE) สำหรับขั้นที่ 1 เพราะถามรหัสผ่านแบบซ่อน

## ขั้นที่ 1 — ตั้งรหัสผ่านเจ้าของ + secret (ครั้งเดียว)

```bash
cd gateway && ./setup_env.sh hands.example.com
```

- ถามรหัสผ่านเจ้าของ (≥ 14 ตัวอักษร พิมพ์แล้วไม่แสดง) ตั้งให้ยาวและไม่ซ้ำที่อื่น แล้วสร้าง secret อื่นให้เอง
- เขียน `~/.endeavor-hands-gateway/gateway.env` (สิทธิ์ 600 อยู่นอก repo) ไม่พิมพ์ secret ออกจอ
- ไฟล์มีอยู่แล้ว → สคริปต์ปฏิเสธ (กันเขียนทับ) ถ้าอยากเปลี่ยนทุก secret ให้ลบไฟล์แล้วรันใหม่ (Gemini จะหลุด ต้องต่อใหม่)
- พิมพ์เป็น **บรรทัดเดียว** อย่าแตกสองบรรทัดตอนวาง (`cd … && ./setup_env.sh …`)

## ขั้นที่ 2 — สร้าง Cloudflare Tunnel + DNS (ครั้งเดียว)

```bash
cd gateway && ./create_tunnel.sh hands.example.com
```

- สร้าง tunnel ชื่อ `endeavor-hands` + CNAME `hands.example.com` และเขียน `~/.endeavor-hands-gateway/cloudflared.yml`
  (ingress → `http://127.0.0.1:8780` อย่างอื่นตอบ 404)
- แก้บัญชี Cloudflare จริง (1 tunnel + 1 DNS record) รันซ้ำได้: ถ้า tunnel มีแล้วจะใช้ตัวเดิม

## ขั้นที่ 3 — เปิด stack แล้วตรวจว่าขึ้น

```bash
cd gateway && ./stack_start.sh
curl -s https://hands.example.com/healthz
```

ต้องเห็น `bridge_connected: true` (gateway + relay + cloudflared ขึ้นครบ) log อยู่ที่ `~/.endeavor-hands-gateway/logs/`
(`gateway.log`, `relay.log`, `cloudflared.log`) ตรวจว่า tunnel ลงทะเบียนกับ Cloudflare จริงด้วย
`curl http://127.0.0.1:20781/ready` (ได้ 200 เมื่อลงทะเบียนแล้ว)

## ขั้นที่ 4 — เพิ่ม Custom app ใน Gemini

1. Gemini → **Settings → Connected apps → Custom apps → Add a custom app**
2. ใส่ URL: `https://hands.example.com/mcp`
3. หน้าที่เด้งขึ้น: กรอกรหัสผ่านเจ้าของ (จากขั้นที่ 1) → หน้า consent กด **Approve**
4. กลับมาที่ Gemini ต้องขึ้น **Connected / Account linked**
5. ทดสอบ: พิมพ์ว่า "ใช้ Endeavor Hands รัน `id -un`" ต้องได้ชื่อผู้ใช้ Mac กลับมา แล้วดู `logs/agent_activity.jsonl`

> คำสั่งที่เป็น `echo "..."` ล้วนจะคืนค่าว่างโดยออกแบบ ใช้ `id -un` ทดสอบแทน

## ขั้นที่ 5 — เปิด/ปิดใช้งานประจำ

| ต้องการ | ทำ |
|---|---|
| เปิด | `cd gateway && ./stack_start.sh` (เปิดเฉพาะส่วนที่ยังไม่รัน) |
| ปิด (ออกจากอินเทอร์เน็ตทันที) | `cd gateway && ./stack_stop.sh` (ปิด tunnel ก่อน แล้ว relay + Hands ลูก แล้ว gateway) |

- ไม่มีตัวเฝ้าให้ใน repo นี้: ถ้า process ตาย ต้องรัน `./stack_start.sh` ใหม่เอง
- Gemini ไม่ต้องต่อใหม่ทุกครั้ง: token อยู่ใน `~/.endeavor-hands-gateway/oauth_gateway.sqlite3`
  (access 1 ชม., refresh หมุนเวียน 7 วัน) เกิน 7 วันที่ไม่ใช้ → ทำขั้นที่ 4 ใหม่

## ถอนสิทธิ์ / กู้คืน

| ต้องการ | ทำ |
|---|---|
| ออกจากอินเทอร์เน็ตทันที | `./stack_stop.sh` |
| ทำให้ token ทุกตัวใช้ไม่ได้ | ลบ `~/.endeavor-hands-gateway/oauth_gateway.sqlite3` |
| เปลี่ยนรหัสผ่าน/secret ทั้งหมด | ลบ `gateway.env` แล้วทำขั้นที่ 1 ใหม่ (+ ขั้นที่ 4 ใน Gemini) |

## ปัญหาที่เคยเจอ

| อาการ | สาเหตุ / ทางแก้ |
|---|---|
| กด Approve แล้วค้างหน้าเดิม | CSP `form-action` ของหน้า consent บล็อกทุก hop ของ redirect (gateway → Google callback → แอป) หน้า consent ต้อง **ไม่มี** `form-action` (มี test กันไว้) |
| relay ต่อ gateway ไม่ได้ในโหมด production | `ENDEAVOR_TRUSTED_HOSTS` ต้องมี `127.0.0.1` (relay ต่อผ่าน loopback) `setup_env.sh` ใส่ให้แล้ว |
| `cd: too many arguments` ตอนรัน setup | วางคำสั่งสองบรรทัดรวมกัน ใช้ `cd … && ./setup_env.sh …` บรรทัดเดียว |
| รหัสผ่านไม่ถูกถาม | ต้องรันใน Terminal จริงที่โต้ตอบได้ |
| `/ready` ได้ 503 นาน / log ขึ้น `Register tunnel error ... context deadline exceeded` | cloudflared ลงทะเบียนกับ Cloudflare ไม่ได้ ดู [cloudflarestatus.com](https://www.cloudflarestatus.com) (เคยเจอเหตุ Tunnel registration ขัดข้อง) รอแล้วรัน `./stack_stop.sh && ./stack_start.sh` ใหม่ |
| `healthz` ขึ้น `bridge_connected: false` | relay ยังไม่ต่อ ดู `logs/relay.log` และ `ENDEAVOR_RELAY_TOKEN` |
| สอง Hands ใช้ `computer` ชนกัน | ChatGPT กับ Gemini ใช้เมาส์/คีย์บอร์ดเครื่องเดียวกัน อย่าสั่งพร้อมกัน |

## ความปลอดภัย (สรุป)

owner login (scrypt) + consent, PKCE S256, token ผูกกับ resource, rate limit, ตรวจ Host, gateway ฟังเฉพาะ
`127.0.0.1`, และ relay ตัด env ของ gateway ทุกตัวออกจาก process Hands (เพราะ `bash`/`python_exec` ส่ง env ให้คำสั่ง)
อย่า import `gateway/` จาก `server.py` และอย่าเอา secret ของ gateway ใส่ env ของ Hands
