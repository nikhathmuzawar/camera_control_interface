from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.contrib.media import MediaPlayer, MediaRecorder
from valkka.onvif import OnVif
from datetime import datetime
import uvicorn
import os, glob
from pydantic import BaseModel
import asyncio

class ToggleRequest(BaseModel):
    on: bool

# ------------------ Camera Globals ------------------
CAMERA_IP = None
CAMERA_PORT = 8000
USER = ""
PASSWORD = ""
deviceIO_service = None
deviceio_type_factory = None
serial_token = None
RTSP_URL = None
recorder = None
pcs = []
is_recording = False

# ------------------ Custom ONVIF Classes ------------------
class MyDeviceIO(OnVif):
    wsdl_file = "https://www.onvif.org/ver10/deviceio.wsdl"
    namespace = "http://www.onvif.org/ver10/deviceIO/wsdl"
    sub_xaddr = "DeviceIO"
    port = "DeviceIOBinding"

class MyDeviceManagement(OnVif):
    wsdl_file = "https://www.onvif.org/ver10/device/wsdl/devicemgmt.wsdl"
    namespace = "http://www.onvif.org/ver10/device/wsdl"
    sub_xaddr = "Device"
    port = "DeviceBinding"

# ------------------ FastAPI Setup ------------------
app = FastAPI()
app.mount("/static", StaticFiles(directory="static"), name="static")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ------------------ Helper ------------------
def send_visca_command(hex_str):
    if not deviceIO_service or not serial_token:
        raise RuntimeError("Camera not initialized. Please set the camera IP first.")
    serial_data = deviceio_type_factory.SerialData(Binary=bytes.fromhex(hex_str))
    resp = deviceIO_service.ws_client.SendReceiveSerialCommand(
        Token=serial_token,
        SerialData=serial_data,
        TimeOut="PT0M6S",
        DataLength="100",
        Delimiter="",
    )
    return resp["Binary"].hex()

# ------------------ Endpoints ------------------
@app.get("/", response_class=HTMLResponse)
async def index():
    with open("static/index.html", "r", encoding="utf-8") as f:
        return f.read()

@app.post("/set_camera")
async def set_camera(request: Request):
    global CAMERA_IP, CAMERA_PORT, deviceIO_service, deviceio_type_factory, serial_token, RTSP_URL
    data = await request.json()
    CAMERA_IP = data.get("ip")
    CAMERA_PORT = int(data.get("port", 8000))

    # Build RTSP URL dynamically (adjust path if your camera uses different)
    RTSP_URL = f"rtsp://{CAMERA_IP}:8554/bandwidth_h264"

    try:
        device_service = MyDeviceManagement(ip=CAMERA_IP, port=CAMERA_PORT, user=USER, password=PASSWORD)
        deviceIO_service = MyDeviceIO(ip=CAMERA_IP, port=CAMERA_PORT, user=USER, password=PASSWORD)
        deviceio_type_factory = deviceIO_service.zeep_client.type_factory("http://www.onvif.org/ver10/deviceIO/wsdl")
        ports = deviceIO_service.ws_client.GetSerialPorts()
        serial_token = ports[0].token
        return {"status": "ok", "ip": CAMERA_IP, "port": CAMERA_PORT, "rtsp": RTSP_URL}
    except Exception as e:
        return {"status": "error", "message": str(e)}

# ------------------ Zoom Control ------------------
@app.post("/zoom")
async def set_zoom(request: Request):
    data = await request.json()
    mag = float(data["zoom"])  # magnification scale (4.25–230)

    if mag < 4.25: mag = 4.25
    if mag > 230: mag = 230

    visca_val = int(((mag - 4.25) / (230 - 4.25)) * 16383)

    p = (visca_val >> 12) & 0x0F
    q = (visca_val >> 8) & 0x0F
    r = (visca_val >> 4) & 0x0F
    s = visca_val & 0x0F

    cmd = f"81 01 04 47 0{p:X} 0{q:X} 0{r:X} 0{s:X} FF"
    resp = send_visca_command(cmd)
    return {"status": "ok", "resp": resp}

# ------------------ Focus Commands ------------------
@app.post("/focus/far_variable")
async def focus_far_variable(request: Request):
    data = await request.json()
    speed = max(0, min(7, int(data["speed"])))
    time_sec = max(0.1, min(5.0, float(data["time"])))

    # Start focus movement
    start_cmd = f"81 01 04 08 2{speed:X} FF"
    resp = send_visca_command(start_cmd)

    # Wait for the specified duration
    await asyncio.sleep(time_sec)

    # Stop focus (speed 0)
    stop_cmd = "81 01 04 08 20 FF"
    send_visca_command(stop_cmd)

    return {"status": "ok", "resp": resp, "stopped_after": time_sec}

@app.post("/focus/near_variable")
async def focus_near_variable(request: Request):
    data = await request.json()
    speed = max(0, min(7, int(data["speed"])))
    time_sec = max(0.1, min(5.0, float(data["time"])))

    # Start near focus movement
    start_cmd = f"81 01 04 08 3{speed:X} FF"
    resp = send_visca_command(start_cmd)

    # Wait for duration
    await asyncio.sleep(time_sec)

    # Stop focus (speed 0)
    stop_cmd = "81 01 04 08 30 FF"
    send_visca_command(stop_cmd)

    return {"status": "ok", "resp": resp, "stopped_after": time_sec}

FOCUS_COMMANDS = {
    "stop_focus": "81 01 04 08 00 FF",
    "far_standard": "81 01 04 08 02 FF",
    "near_standard": "81 01 04 08 03 FF",
    "auto_focus": "81 01 04 38 02 FF",
    "manual_focus": "81 01 04 38 03 FF",
    "auto_manual_focus": "81 01 04 38 10 FF",
    "one_push_trigger": "81 01 04 18 01 FF",
    "infinity_focus": "81 01 04 18 02 FF",
    "normal_af_mode": "81 01 04 57 00 FF",
    "interval_af_mode": "81 01 04 57 01 FF",
    "zoom_trigger_af": "81 01 04 57 02 FF"
}

@app.post("/mirror_image/mirror_image")
async def set_mirror_image(req: ToggleRequest):
    cmd = "81 01 04 61 02 FF" if req.on else "81 01 04 61 03 FF"
    resp = send_visca_command(cmd)
    return {"status": "ok", "resp": resp}

@app.post("/picture_flip/picture_flip")
async def set_picture_flip(req: ToggleRequest):
    cmd = "81 01 04 66 02 FF" if req.on else "81 01 04 66 03 FF"
    resp = send_visca_command(cmd)
    return {"status": "ok", "resp": resp}


@app.post("/focus/{command}")
async def focus_command(command: str):
    if command not in FOCUS_COMMANDS:
        return {"status": "error", "message": "Unknown focus command"}
    resp = send_visca_command(FOCUS_COMMANDS[command])
    return {"status": "ok", "resp": resp}

# ------------------ ICR Commands ------------------
ICR_COMMANDS = {
    "icr_off": "81 01 04 66 03 FF",
    "icr_night": "81 01 04 01 02 FF",
    "icr_day": "81 01 04 01 03 FF",
    "icr_auto": "81 01 04 51 02 FF",
    "icr_ext_in": "81 01 04 51 05 FF",
    "icr_burst_on": "81 01 04 72 02 FF",
    "icr_burst_off": "81 01 04 72 03 FF",
    "ir_detect_on": "81 01 04 6E 02 FF",
    "ir_detect_off": "81 01 04 6E 03 FF"
}

@app.post("/icr/{command}")
async def icr_command(command: str):
    if command not in ICR_COMMANDS:
        return {"status": "error", "message": "Unknown ICR command"}
    resp = send_visca_command(ICR_COMMANDS[command])
    return {"status": "ok", "resp": resp}

# ------------------ WebRTC Offer (with Recording) ------------------
@app.post("/offer")
async def offer(request: Request):
    global RTSP_URL, pcs

    if not RTSP_URL:
        return {"error": "Camera IP not set. Please configure the camera first."}

    params = await request.json()
    offer = RTCSessionDescription(sdp=params["sdp"], type=params["type"])
    pc = RTCPeerConnection()
    pcs.append(pc)

    # Media source
    player = MediaPlayer(RTSP_URL, format="rtsp", options={
        "rtsp_transport": "tcp",
        "fflags": "nobuffer",
        "flags": "low_delay",
        "threads": "1",
        "framedrop": "1",
        "max_delay": "500000"
    })

    if player.video:
        pc.addTrack(player.video)

    @pc.on("connectionstatechange")
    async def on_connectionstatechange():
        if pc.connectionState in ["failed", "closed", "disconnected"]:
            pcs.remove(pc)

    await pc.setRemoteDescription(offer)
    answer = await pc.createAnswer()
    await pc.setLocalDescription(answer)

    return {
        "sdp": pc.localDescription.sdp,
        "type": pc.localDescription.type,
    }

"""@app.post("/start_recording")
async def start_recording():
    global recorder, is_recording

    if recorder and recorder.is_active:  # prevent multiple starts
        return {"status": "already recording"}

    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    filename = f"recordings/output_{timestamp}.mp4"
    os.makedirs("recordings", exist_ok=True)

    recorder = MediaRecorder(filename)

    # Add video tracks from all peer connections
    for pc in pcs:
        for sender in pc.getSenders():
            if sender.track:
                recorder.addTrack(sender.track)

    await recorder.start()
    is_recording = True
    return {"status": "recording started", "filename": filename}


@app.post("/stop_recording")
async def stop_recording():
    global recorder

    if recorder and is_recording:
        await recorder.stop()
        recorder = None
        return {"status": "recording stopped"}
    else:
        return {"status": "no active recording"}
"""

# ------------------ Main ------------------
if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
