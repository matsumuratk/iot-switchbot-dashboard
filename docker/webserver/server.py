import json
import logging
import os
from datetime import datetime

from dotenv import load_dotenv
from flask import Flask, jsonify, request, send_from_directory
from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS

# Logging
formatter = "[%(levelname)-8s] %(asctime)s %(funcName)s %(message)s"
logging.basicConfig(level=logging.INFO, format=formatter)
logger = logging.getLogger(__name__)

load_dotenv(".env")

# Flask
app = Flask(__name__)

# InfluxDB
INFLUXDB_TOKEN = os.environ["INFLUXDB_TOKEN"]
bucket = "switchbot"
client = InfluxDBClient(url="http://influxdb:8086", token=INFLUXDB_TOKEN, org="org")
write_api = client.write_api(write_options=SYNCHRONOUS)

# OTAファームウェア配信用ディレクトリ（manifest.jsonと.binファイルを手動配置する運用）
FIRMWARE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "firmware")
FIRMWARE_MANIFEST_PATH = os.path.join(FIRMWARE_DIR, "manifest.json")


def _tag_node_and_gateway(p: Point, node_id, gateway_id, node_name=None) -> Point:
    """nodeId/gatewayId/nodeNameが指定されていればPointにタグとして付与する（複数ノード・複数ゲートウェイを区別するため）"""

    if node_id is not None:
        p = p.tag("nodeId", str(node_id))

    if gateway_id is not None:
        p = p.tag("gatewayId", str(gateway_id))

    if node_name is not None:
        p = p.tag("nodeName", str(node_name))

    return p


def save_m5stick_data(m5stick_data: dict, node_id=None, gateway_id=None, node_name=None):
    """M5StickのデータをInfluxDBに保存する"""

    battery_voltage = m5stick_data.get("batteryVoltage")
    battery_level = m5stick_data.get("batteryLevel")
    is_charging = m5stick_data.get("isCharging")

    if battery_voltage is None:
        raise ValueError("batteryVoltage is required")

    # M5Stickのデータを保存
    p = Point("M5Stick").field("batteryVoltage", float(battery_voltage))
    p = _tag_node_and_gateway(p, node_id, gateway_id, node_name)

    if battery_level is not None:
        p = p.field("batteryLevel", float(battery_level))

    if is_charging is not None:
        p = p.field("isCharging", bool(is_charging))

    write_api.write(bucket=bucket, record=p)
    logger.info(f"Saved M5Stick data: voltage={battery_voltage}, level={battery_level}, charging={is_charging}, nodeId={node_id}, gatewayId={gateway_id}, nodeName={node_name}")


def save_m5stick_extra_sensors(weight, ds18b20_temperature, node_id=None, gateway_id=None, node_name=None):
    """M5Stick本体に追加されたセンサー（HX711重量センサー、DS18B20温度センサー）のデータをInfluxDBに保存する

    どちらもオプション。呼び出し側は少なくとも一方がNoneでないときのみ呼び出すこと。
    """

    p = Point("M5Stick")
    p = _tag_node_and_gateway(p, node_id, gateway_id, node_name)

    if weight is not None:
        p = p.field("weight", float(weight))

    if ds18b20_temperature is not None:
        p = p.field("ds18b20Temperature", float(ds18b20_temperature))

    write_api.write(bucket=bucket, record=p)
    logger.info(f"Saved M5Stick extra sensor data: weight={weight}, ds18b20Temperature={ds18b20_temperature}, nodeId={node_id}, gatewayId={gateway_id}, nodeName={node_name}")


def save_diagnostics(diagnostics: dict, node_id=None, gateway_id=None, node_name=None):
    """M5Stickの診断情報（電波状況・BLE検出数・OTA確認結果等）をInfluxDBに保存する

    USBを繋がずにシリアルモニタ相当の状態を後から確認できるようにするための情報。
    """

    p = Point("M5StickDiagnostics")
    p = _tag_node_and_gateway(p, node_id, gateway_id, node_name)

    # 低カーディナリティな文字列項目はtagとして保存（Grafanaでのフィルタ・グルーピング用）
    for tag_key in ("firmwareVersion", "resetReason", "operatorName"):
        tag_value = diagnostics.get(tag_key)
        if tag_value is not None:
            p = p.tag(tag_key, str(tag_value))

    for field_key in ("freeHeap", "signalQuality", "bleFound", "bleTotal"):
        field_value = diagnostics.get(field_key)
        if field_value is not None:
            p = p.field(field_key, int(field_value))

    for field_key in ("hx711Ok", "otaChecked", "otaAvailable"):
        field_value = diagnostics.get(field_key)
        if field_value is not None:
            p = p.field(field_key, bool(field_value))

    # otaErrorは問題があった場合のみ含まれる（正常時はキー自体が省略される）
    ota_error = diagnostics.get("otaError")
    if ota_error is not None:
        p = p.field("otaError", str(ota_error))

    write_api.write(bucket=bucket, record=p)
    logger.info(f"Saved M5Stick diagnostics: {diagnostics}, nodeId={node_id}, gatewayId={gateway_id}, nodeName={node_name}")


def save_device_data(device_data: dict, node_id=None):
    """HTTPリクエストから受け取ったデバイスデータをInfluxDBに保存する"""

    device_name = device_data.get("deviceName")
    humidity = device_data.get("humidity")
    temperature = device_data.get("temperature")
    battery = device_data.get("battery")

    if not device_name:
        raise ValueError("deviceName is required")

    if humidity is None or temperature is None:
        raise ValueError("humidity and temperature are required")

    # 全てのデータを温湿度センサーとして保存
    p = (
        Point("WoIOSensor")
        .tag("device_name", device_name)
        .field("humidity", float(humidity))
        .field("temperature", float(temperature))
    )

    # nodeIdは送信元ノードの識別用（重複排除をすり抜けた場合の切り分けや送信ノード一覧表示に使う）
    if node_id is not None:
        p = p.tag("nodeId", str(node_id))

    # バッテリー情報はオプション
    if battery is not None:
        p = p.field("battery", float(battery))

    write_api.write(bucket=bucket, record=p)
    logger.info(f"Saved sensor data: {device_name} (temp={temperature}, hum={humidity}, battery={battery}, nodeId={node_id})")


def save_gateway_heartbeat(heartbeat: dict):
    """ゲートウェイ（LoRa中継機）のハートビート情報をInfluxDBに保存する

    LoRaパケットが届かない時間帯でも、ゲートウェイ自体が生存していることをサーバーに伝えるための情報。
    任意で`nodes`配列（ゲートウェイが把握している送信ノードごとの最終受信状況）を含められる。

    戻り値: (nodes_saved, nodes_errors) - nodesの処理結果
    """

    gateway_id = heartbeat.get("gatewayId")
    transport = heartbeat.get("transport")
    uptime_seconds = heartbeat.get("uptimeSeconds")
    firmware_version = heartbeat.get("firmwareVersion")

    if not gateway_id:
        raise ValueError("gatewayId is required")

    p = Point("GatewayHeartbeat").tag("gatewayId", str(gateway_id))

    if transport is not None:
        p = p.tag("transport", str(transport))

    if firmware_version is not None:
        p = p.tag("firmwareVersion", str(firmware_version))

    if uptime_seconds is not None:
        p = p.field("uptimeSeconds", int(uptime_seconds))

    last_lora_packet_ago_seconds = heartbeat.get("lastLoraPacketAgoSeconds")
    if last_lora_packet_ago_seconds is not None:
        p = p.field("lastLoraPacketAgoSeconds", int(last_lora_packet_ago_seconds))

    write_api.write(bucket=bucket, record=p)
    logger.info(f"Saved gateway heartbeat: {heartbeat}")

    nodes_saved = 0
    nodes_errors = []
    nodes = heartbeat.get("nodes")
    if nodes:
        for i, node in enumerate(nodes):
            try:
                save_node_status(node, gateway_id)
                nodes_saved += 1
            except ValueError as e:
                error_msg = f"Node {i}: {str(e)}"
                logger.error(error_msg)
                nodes_errors.append(error_msg)
            except Exception as e:
                error_msg = f"Node {i}: Unexpected error - {str(e)}"
                logger.error(error_msg)
                nodes_errors.append(error_msg)

    return nodes_saved, nodes_errors


def save_node_status(node: dict, gateway_id):
    """ゲートウェイが把握している送信ノード1件分の最終受信状況をInfluxDBに保存する

    ハートビートの`nodes`配列の要素（nodeId, nodeName, lastSeenAgoSeconds, weight）から呼ばれる。
    送信ノード一覧パネルで、ゲートウェイ視点での最終LoRa受信時刻・重量を表示するための情報。
    """

    node_id = node.get("nodeId")
    node_name = node.get("nodeName")
    last_seen_ago_seconds = node.get("lastSeenAgoSeconds")
    weight = node.get("weight")

    if node_id is None:
        raise ValueError("nodeId is required")

    p = Point("NodeStatus").tag("nodeId", str(node_id)).tag("gatewayId", str(gateway_id))

    if node_name is not None:
        p = p.tag("nodeName", str(node_name))

    if last_seen_ago_seconds is not None:
        p = p.field("lastSeenAgoSeconds", int(last_seen_ago_seconds))

    if weight is not None:
        p = p.field("weight", float(weight))

    write_api.write(bucket=bucket, record=p)
    logger.info(f"Saved node status: nodeId={node_id}, nodeName={node_name}, gatewayId={gateway_id}, lastSeenAgoSeconds={last_seen_ago_seconds}, weight={weight}")


@app.route("/health", methods=["GET"])
def health_check():
    """ヘルスチェックエンドポイント"""
    return jsonify({"status": "ok", "timestamp": datetime.now().isoformat()}), 200


@app.route("/api/devices", methods=["GET"])
def get_devices():
    """デバイス一覧を返すエンドポイント

    device_list.jsonファイルの内容を返す
    """
    try:
        device_file_path = "device_list.json"

        if not os.path.exists(device_file_path):
            logger.error(f"Device list file not found: {device_file_path}")
            return jsonify({"error": "Device list file not found"}), 404

        with open(device_file_path, "r", encoding="utf-8") as f:
            device_list = json.load(f)

        logger.info(f"Returned device list")

        # device_list.jsonをそのまま返す
        return jsonify(device_list), 200

    except json.JSONDecodeError as e:
        logger.error(f"JSON decode error: {str(e)}")
        return jsonify({"error": "Invalid JSON in device list file"}), 500
    except Exception as e:
        logger.error(f"Error reading device list: {str(e)}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/sensor-data", methods=["POST"])
def receive_sensor_data():
    """センサーデータを受信するエンドポイント

    リクエストボディの形式:
    {
        "nodeId": 1,                 // 送信元ノードのID。1以上が送信ノード、0はゲートウェイ自身のセンサーを表す予約値。任意
        "gatewayId": "0000B0AF488FEE68",  // 中継したゲートウェイのID（ESP32のCHIP_ID等）。任意
        "nodeName": "12_thermohygrometer",  // 送信元ノードの名前。任意
        "m5stick": {
            "batteryVoltage": 3800,
            "batteryLevel": 85,
            "isCharging": false
        },
        "devices": [
            {
                "deviceName": "Device1",
                "temperature": 23.5,
                "humidity": 60,
                "battery": 95
            }
        ],
        "weight": 123.4,             // HX711重量センサー(g)。任意
        "ds18b20Temperature": 25.3,  // DS18B20温度センサー(℃)。任意
        "diagnostics": {              // 診断情報。任意
            "firmwareVersion": "2.0.0",
            "resetReason": "poweron",
            "freeHeap": 158984,
            "signalQuality": 15,
            "operatorName": "SoftBank",
            "bleFound": 1,
            "bleTotal": 4,
            "hx711Ok": true,
            "otaChecked": true,
            "otaAvailable": false,
            "otaError": "download HTTP 404"  // 問題があった場合のみ
        }
    }

    nodeId/gatewayId/nodeNameはいずれも任意。省略時は複数ノード・複数ゲートウェイの区別がつかない
    （既存の単一ゲートウェイ構成との後方互換のため）。
    """
    try:
        data = request.get_json()

        if not data:
            return jsonify({"error": "No JSON data provided"}), 400

        node_id = data.get("nodeId")
        gateway_id = data.get("gatewayId")
        node_name = data.get("nodeName")

        # M5Stickのデータを保存
        m5stick_saved = False
        m5stick_error = None
        m5stick_data = data.get("m5stick")
        if m5stick_data:
            try:
                save_m5stick_data(m5stick_data, node_id, gateway_id, node_name)
                m5stick_saved = True
            except ValueError as e:
                m5stick_error = f"M5Stick: {str(e)}"
                logger.error(m5stick_error)
            except Exception as e:
                m5stick_error = f"M5Stick: Unexpected error - {str(e)}"
                logger.error(m5stick_error)

        # M5Stick本体の追加センサー（重量・DS18B20温度）を保存
        # どちらも任意項目。存在しない場合は何もしない（エラーにしない）
        extra_sensors_saved = False
        extra_sensors_error = None
        weight = data.get("weight")
        ds18b20_temperature = data.get("ds18b20Temperature")
        if weight is not None or ds18b20_temperature is not None:
            try:
                save_m5stick_extra_sensors(weight, ds18b20_temperature, node_id, gateway_id, node_name)
                extra_sensors_saved = True
            except Exception as e:
                extra_sensors_error = f"M5Stick extra sensors: Unexpected error - {str(e)}"
                logger.error(extra_sensors_error)

        # 診断情報（電波状況・BLE検出数・OTA確認結果等）を保存
        # 任意項目。存在しない場合は何もしない（エラーにしない）
        diagnostics_saved = False
        diagnostics_error = None
        diagnostics = data.get("diagnostics")
        if diagnostics:
            try:
                save_diagnostics(diagnostics, node_id, gateway_id, node_name)
                diagnostics_saved = True
            except Exception as e:
                diagnostics_error = f"Diagnostics: Unexpected error - {str(e)}"
                logger.error(diagnostics_error)

        devices = data.get("devices")
        if devices is None:
            return jsonify({"error": "devices field is required"}), 400

        if not isinstance(devices, list):
            return jsonify({"error": "devices must be an array"}), 400

        # 各デバイスのデータを保存
        saved_count = 0
        errors = []

        for i, device in enumerate(devices):
            try:
                save_device_data(device, node_id)
                saved_count += 1
            except ValueError as e:
                error_msg = f"Device {i}: {str(e)}"
                logger.error(error_msg)
                errors.append(error_msg)
            except Exception as e:
                error_msg = f"Device {i}: Unexpected error - {str(e)}"
                logger.error(error_msg)
                errors.append(error_msg)

        response = {
            "success": True,
            "saved": saved_count,
            "total": len(devices),
            "m5stick_saved": m5stick_saved,
            "extra_sensors_saved": extra_sensors_saved,
            "diagnostics_saved": diagnostics_saved,
            "timestamp": datetime.now().isoformat()
        }

        if m5stick_error:
            if "errors" not in response:
                response["errors"] = []
            response["errors"].append(m5stick_error)

        if extra_sensors_error:
            if "errors" not in response:
                response["errors"] = []
            response["errors"].append(extra_sensors_error)

        if diagnostics_error:
            if "errors" not in response:
                response["errors"] = []
            response["errors"].append(diagnostics_error)

        if errors:
            if "errors" not in response:
                response["errors"] = []
            response["errors"].extend(errors)

        logger.info(f"Processed {saved_count}/{len(devices)} devices")

        return jsonify(response), 200

    except Exception as e:
        logger.error(f"Request processing error: {str(e)}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/gateway-heartbeat", methods=["POST"])
def receive_gateway_heartbeat():
    """ゲートウェイ（LoRa中継機）のハートビートを受信するエンドポイント

    LoRaパケットの転送が無い時間帯でも、ゲートウェイ自体が生存していることを定期的に
    サーバーへ伝えるためのもの。リクエストボディの形式:
    {
        "gatewayId": "0000B0AF488FEE68",  // ESP32のCHIP_ID等、固定値
        "transport": "WiFi",               // "WiFi" または "LTE"
        "uptimeSeconds": 12345,
        "lastLoraPacketAgoSeconds": 420,  // 最後にLoRaパケットを受けてから何秒経過したか。未受信ならnull/省略
        "firmwareVersion": "1.1.0",
        "nodes": [                          // ゲートウェイが把握している送信ノードごとの最終受信状況。任意
            {
                "nodeId": 1,
                "nodeName": "12_thermohygrometer",
                "lastSeenAgoSeconds": 300,
                "weight": 123.4               // 任意
            }
        ]
    }
    """
    try:
        data = request.get_json()

        if not data:
            return jsonify({"error": "No JSON data provided"}), 400

        try:
            nodes_saved, nodes_errors = save_gateway_heartbeat(data)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

        response = {
            "success": True,
            "nodes_saved": nodes_saved,
            "nodes_total": len(data.get("nodes") or []),
            "timestamp": datetime.now().isoformat(),
        }

        if nodes_errors:
            response["errors"] = nodes_errors

        return jsonify(response), 200

    except Exception as e:
        logger.error(f"Request processing error: {str(e)}")
        return jsonify({"error": str(e)}), 500


@app.route("/api/firmware/latest", methods=["GET"])
def get_latest_firmware():
    """OTAファームウェア更新エンドポイント

    M5Stickが起動時にGETし、レスポンスのversionが自機のFIRMWARE_VERSIONと異なれば
    urlからダウンロード・書き込みを行う。firmware/manifest.jsonを手動で配置して運用する。

    レスポンス形式:
    {
        "version": "2.0.1",
        "url": "/firmware/2.0.1.bin",
        "md5": "d41d8cd98f00b204e9800998ecf8427e"  // 任意
    }
    """
    try:
        if not os.path.exists(FIRMWARE_MANIFEST_PATH):
            logger.info("No firmware manifest found; skipping OTA")
            return jsonify({"error": "No firmware manifest found"}), 404

        with open(FIRMWARE_MANIFEST_PATH, "r", encoding="utf-8") as f:
            manifest = json.load(f)

        version = manifest.get("version")
        filename = manifest.get("file")

        if not version or not filename:
            logger.error("Firmware manifest is missing 'version' or 'file'")
            return jsonify({"error": "Invalid firmware manifest"}), 500

        bin_path = os.path.join(FIRMWARE_DIR, filename)
        if not os.path.exists(bin_path):
            logger.error(f"Firmware binary not found: {bin_path}")
            return jsonify({"error": "Firmware binary not found"}), 404

        response = {"version": version, "url": f"/firmware/{filename}"}
        if manifest.get("md5"):
            response["md5"] = manifest["md5"]

        logger.info(f"Returned firmware manifest: version={version}")
        return jsonify(response), 200

    except json.JSONDecodeError as e:
        logger.error(f"Firmware manifest JSON decode error: {str(e)}")
        return jsonify({"error": "Invalid JSON in firmware manifest"}), 500
    except Exception as e:
        logger.error(f"Error reading firmware manifest: {str(e)}")
        return jsonify({"error": str(e)}), 500


@app.route("/firmware/<path:filename>", methods=["GET"])
def get_firmware_file(filename):
    """ファームウェア.binファイルを配信するエンドポイント"""
    return send_from_directory(FIRMWARE_DIR, filename, as_attachment=False)


if __name__ == "__main__":
    # 0.0.0.0でリッスンしてDockerコンテナ外からもアクセス可能に
    app.run(host="0.0.0.0", port=5000, debug=False)
