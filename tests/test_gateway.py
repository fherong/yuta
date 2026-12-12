import json
import tempfile
import unittest
from concurrent.futures import Future
from urllib.error import HTTPError
from types import SimpleNamespace
from urllib.request import Request, urlopen
from unittest.mock import Mock, patch

from camera_preview import (
    CameraPreviewServer,
    configure_site_wifi,
    get_camera_ip_address,
    get_network_status,
    scan_site_wifi,
    validate_ocr_region,
)
from gateway import (
    OCR_FIELDS,
    MeterReadingStatusError,
    _send_camera_ip_address,
    _save_record,
    _handle_capture_event,
    build_ocr_test_record,
    capture_last_stable_reading,
    open_camera,
    open_usb_camera,
    parse_ut501a_reading,
    read_ut501a_frame,
    run_ocr_gateway,
)
from gatewayy import TelemetryQueue


class OCRReadingTests(unittest.TestCase):
    class ImmediateExecutor:
        def submit(self, function, frame):
            future = Future()
            future.set_result(function(frame))
            return future

    def test_opens_default_usb_camera_by_index(self):
        cv2 = Mock()
        camera = Mock()
        camera.isOpened.return_value = True
        cv2.VideoCapture.return_value = camera

        with patch("gateway.os.getenv", return_value="0"):
            opened_camera = open_usb_camera(cv2)

        self.assertIs(opened_camera, camera)
        cv2.VideoCapture.assert_called_once_with(0)

    def test_accepts_usb_device_path_and_releases_unavailable_camera(self):
        cv2 = Mock()
        camera = Mock()
        camera.isOpened.return_value = False
        cv2.VideoCapture.return_value = camera

        with self.assertRaisesRegex(RuntimeError, "/dev/video1"):
            open_usb_camera(cv2, "/dev/video1")

        cv2.VideoCapture.assert_called_once_with("/dev/video1")
        camera.release.assert_called_once_with()

    def test_opens_picamera2_camera_and_adapts_frames_for_gateway(self):
        picamera2 = Mock()
        picamera2.capture_array.return_value = object()
        picamera2_module = SimpleNamespace(Picamera2=Mock(return_value=picamera2))
        cv2 = Mock()

        with patch.dict("sys.modules", {"picamera2": picamera2_module}):
            camera = open_camera(cv2, backend="picamera2")

        picamera2.configure.assert_called_once_with(
            picamera2.create_video_configuration.return_value
        )
        picamera2.start.assert_called_once_with()
        success, frame = camera.read()
        self.assertTrue(success)
        self.assertIs(frame, picamera2.capture_array.return_value)
        camera.release()
        picamera2.stop.assert_called_once_with()
        picamera2.close.assert_called_once_with()
        cv2.VideoCapture.assert_not_called()

    def test_usb_backend_remains_available(self):
        cv2 = Mock()
        camera = Mock()
        camera.isOpened.return_value = True
        cv2.VideoCapture.return_value = camera

        self.assertIs(open_camera(cv2, backend="usb", device="/dev/video2"), camera)
        cv2.VideoCapture.assert_called_once_with("/dev/video2")

    def test_local_camera_preview_serves_page_and_mjpeg_frames(self):
        server = CameraPreviewServer("127.0.0.1", 0)
        server.frame_buffer.publish(b"test-jpeg-frame")
        server.start()

        try:
            base_url = f"http://127.0.0.1:{server.address[1]}"
            with urlopen(f"{base_url}/", timeout=2) as response:
                page = response.read().decode("utf-8")
            self.assertIn("Y.U.T.A. Telemetry System", page)
            self.assertIn("Camera Preview", page)
            self.assertIn("#fbf9f5", page)
            self.assertIn("[hidden] { display: none !important; }", page)
            self.assertIn("Select the meter display to focus OCR", page)
            self.assertIn('id="ocr-region-box"', page)
            self.assertIn('id="apply-ocr-region"', page)
            self.assertIn("OCR will read only inside the box", page)
            self.assertIn('id="ocr-monitor"', page)
            self.assertIn("/api/ocr-status", page)
            self.assertIn("Set up site Wi-Fi", page)
            self.assertIn('id="network-select"', page)
            self.assertIn('id="scan-networks"', page)
            self.assertIn('id="network-mode"', page)
            self.assertIn('id="firebase-status"', page)

            with urlopen(f"{base_url}/stream.mjpg", timeout=2) as response:
                self.assertIn("multipart/x-mixed-replace", response.headers["Content-Type"])
                self.assertEqual(response.readline(), b"--frame\r\n")
                response.readline()
                response.readline()
                self.assertEqual(response.readline(), b"\r\n")
                frame_bytes = response.read(len(b"test-jpeg-frame"))
            self.assertEqual(frame_bytes, b"test-jpeg-frame")
        finally:
            server.close()

    def test_ocr_region_api_validates_and_stores_a_selection(self):
        server = CameraPreviewServer("127.0.0.1", 0)
        server.start()

        try:
            base_url = f"http://127.0.0.1:{server.address[1]}"
            with urlopen(f"{base_url}/api/ocr-region", timeout=2) as response:
                self.assertIsNone(json.loads(response.read())["region"])

            request = Request(
                f"{base_url}/api/ocr-region",
                data=json.dumps(
                    {"region": {"x": 0.1, "y": 0.2, "width": 0.5, "height": 0.3}}
                ).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=2) as response:
                region = json.loads(response.read())["region"]

            self.assertEqual(region, {"x": 0.1, "y": 0.2, "width": 0.5, "height": 0.3})
            self.assertEqual(server.get_ocr_region(), region)

            invalid_request = Request(
                f"{base_url}/api/ocr-region",
                data=json.dumps({"region": {"x": 0.8, "y": 0.2, "width": 0.5, "height": 0.3}}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as error:
                urlopen(invalid_request, timeout=2)
            self.assertEqual(error.exception.code, 400)
        finally:
            server.close()

    def test_ocr_region_rejects_non_finite_coordinates(self):
        with self.assertRaisesRegex(ValueError, "finite"):
            validate_ocr_region(
                {"x": float("nan"), "y": 0, "width": 0.5, "height": 0.5}
            )

    def test_ocr_status_api_reports_the_latest_candidate(self):
        server = CameraPreviewServer("127.0.0.1", 0)
        server.set_ocr_status("candidate", "Candidate (not saved): 25 G", 25)
        server.start()

        try:
            with urlopen(
                f"http://127.0.0.1:{server.address[1]}/api/ocr-status",
                timeout=2,
            ) as response:
                status = json.loads(response.read())

            self.assertEqual(
                status,
                {
                    "phase": "candidate",
                    "message": "25",
                    "valueGOhm": 25,
                },
            )
        finally:
            server.close()

    def test_network_status_api_reports_pi_and_firebase_connection_states(self):
        status = {
            "networkMode": "site_wifi",
            "firebaseReachable": True,
        }
        server = CameraPreviewServer("127.0.0.1", 0)
        server.start()

        try:
            with patch("camera_preview.get_network_status", return_value=status):
                with urlopen(
                    f"http://127.0.0.1:{server.address[1]}/api/network-status",
                    timeout=2,
                ) as response:
                    payload = json.loads(response.read())

            self.assertEqual(payload, status)
        finally:
            server.close()

    def test_network_status_detects_hotspot_and_firebase_tls_connectivity(self):
        with patch(
            "camera_preview.subprocess.run",
            return_value=SimpleNamespace(stdout="YUTA-Setup\n"),
        ), patch(
            "camera_preview.socket.create_connection",
        ) as create_connection, patch(
            "camera_preview.ssl.create_default_context",
        ) as create_context:
            create_context.return_value.wrap_socket.return_value.__enter__.return_value = Mock()
            status = get_network_status()

        self.assertEqual(
            status,
            {"networkMode": "setup_hotspot", "firebaseReachable": True},
        )
        create_connection.assert_called_once()

    def test_network_status_reports_firebase_offline_when_tls_connection_fails(self):
        with patch(
            "camera_preview.subprocess.run",
            return_value=SimpleNamespace(stdout="YUTA-Site\n"),
        ), patch(
            "camera_preview.socket.create_connection",
            side_effect=OSError("network unavailable"),
        ):
            status = get_network_status()

        self.assertEqual(
            status,
            {"networkMode": "site_wifi", "firebaseReachable": False},
        )

    def test_camera_ip_uses_the_active_site_wifi_address(self):
        with patch(
            "camera_preview.subprocess.run",
            side_effect=[
                SimpleNamespace(stdout="YUTA-Site\n"),
                SimpleNamespace(stdout="192.168.1.15/24\n"),
            ],
        ) as run:
            address = get_camera_ip_address()

        self.assertEqual(address, "192.168.1.15")
        self.assertEqual(
            run.call_args.args[0],
            [
                "nmcli",
                "-g",
                "IP4.ADDRESS",
                "connection",
                "show",
                "--active",
                "id",
                "YUTA-Site",
            ],
        )

    def test_camera_ip_uses_the_setup_hotspot_address_when_active(self):
        with patch(
            "camera_preview.subprocess.run",
            side_effect=[
                SimpleNamespace(stdout="YUTA-Setup\n"),
                SimpleNamespace(stdout="10.42.0.1/24\n"),
            ],
        ):
            address = get_camera_ip_address()

        self.assertEqual(address, "10.42.0.1")

    def test_camera_ip_reports_unavailable_without_an_active_yuta_network(self):
        with patch(
            "camera_preview.subprocess.run",
            return_value=SimpleNamespace(stdout="Wired connection 1\n"),
        ):
            self.assertIsNone(get_camera_ip_address())

    def test_camera_ip_response_is_sent_to_the_arduino(self):
        arduino = Mock()
        with patch("gateway.get_camera_ip_address", return_value="192.168.1.15"):
            _send_camera_ip_address(arduino)

        arduino.write.assert_called_once_with(b"CAMERA_IP|192.168.1.15\n")
        arduino.flush.assert_called_once_with()

    def test_wifi_setup_endpoint_rejects_non_hotspot_clients(self):
        server = CameraPreviewServer("127.0.0.1", 0)
        server.start()

        try:
            request = Request(
                f"http://127.0.0.1:{server.address[1]}/api/wifi",
                data=json.dumps({
                    "ssid": "Plant-WiFi",
                    "password": "password123",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as error:
                urlopen(request, timeout=2)
            self.assertEqual(error.exception.code, 403)
        finally:
            server.close()

    def test_wifi_configuration_is_restricted_to_setup_hotspot_clients(self):
        with patch("camera_preview.subprocess.run") as run:
            with self.assertRaisesRegex(PermissionError, "YUTA-Setup"):
                configure_site_wifi("192.168.1.25", "Plant-WiFi", "password123")
        run.assert_not_called()

    def test_wifi_configuration_uses_the_privileged_fixed_helper(self):
        with patch(
            "camera_preview.subprocess.run",
            return_value=SimpleNamespace(returncode=0),
        ) as run:
            message = configure_site_wifi(
                "10.42.0.25",
                "Plant-WiFi",
                "password123",
            )

        self.assertIn("joined this Wi-Fi", message)
        self.assertIn("check the connection status", message)
        self.assertEqual(
            run.call_args.args[0],
            ["sudo", "-n", "/usr/local/sbin/yuta-configure-wifi"],
        )
        self.assertEqual(
            json.loads(run.call_args.kwargs["input"]),
            {
                "action": "connect",
                "ssid": "Plant-WiFi",
                "password": "password123",
            },
        )
        self.assertEqual(run.call_args.kwargs["timeout"], 30)

    def test_wifi_scan_is_restricted_to_setup_hotspot_clients(self):
        with patch("camera_preview.subprocess.run") as run:
            with self.assertRaisesRegex(PermissionError, "YUTA-Setup"):
                scan_site_wifi("192.168.1.25")
        run.assert_not_called()

    def test_wifi_scan_uses_the_privileged_fixed_helper(self):
        networks = [
            {"ssid": "Plant-WiFi", "signal": 82, "security": "WPA2"},
        ]
        with patch(
            "camera_preview.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout=json.dumps(networks)),
        ) as run:
            result = scan_site_wifi("10.42.0.25")

        self.assertEqual(result, networks)
        self.assertEqual(
            run.call_args.args[0],
            ["sudo", "-n", "/usr/local/sbin/yuta-configure-wifi"],
        )
        self.assertEqual(
            json.loads(run.call_args.kwargs["input"]),
            {"action": "scan"},
        )

    def test_parses_a_single_ut501a_reading(self):
        self.assertEqual(parse_ut501a_reading(" 1,25 GΩ "), 1.25)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            parse_ut501a_reading("not a reading")
        with self.assertRaisesRegex(ValueError, "exactly one"):
            parse_ut501a_reading("1.2 500 G")

    def test_normalizes_readings_and_defaults_unitless_values_to_megohms(self):
        self.assertEqual(parse_ut501a_reading("110 MΩ"), 0.11)
        self.assertEqual(parse_ut501a_reading("0.11 GΩ"), 0.11)
        self.assertEqual(parse_ut501a_reading("125"), 0.125)
        self.assertEqual(parse_ut501a_reading("130"), 0.13)
        self.assertEqual(parse_ut501a_reading("50.5"), 0.0505)

    def test_identifies_non_numeric_meter_statuses(self):
        with self.assertRaisesRegex(MeterReadingStatusError, "over-range") as error:
            parse_ut501a_reading("O.L MΩ")
        self.assertEqual(error.exception.error_code, "OVER_RANGE")
        with self.assertRaisesRegex(MeterReadingStatusError, "ERR"):
            parse_ut501a_reading("ERR")

    def test_reads_a_value_anywhere_in_the_full_frame(self):
        class Frame:
            shape = (100, 120)

        class Image:
            width = 100
            height = 60

            def crop(self, _region):
                raise AssertionError("OCR should not rely on a fixed crop")

            def convert(self, _mode):
                return self

            def resize(self, size, _resample):
                self.width, self.height = size
                return self

            def filter(self, _filter):
                return self

            def point(self, _transform):
                return self

        image = Image()
        pytesseract = Mock()
        pytesseract.image_to_string.return_value = "UT501A\n110 M"

        with patch("PIL.Image.fromarray", return_value=image), patch(
            "PIL.ImageOps.autocontrast",
            side_effect=lambda value: value,
        ):
            text = read_ut501a_frame(Frame(), pytesseract)

        self.assertEqual(text, "110 M")
        self.assertEqual(pytesseract.image_to_string.call_count, 1)
        self.assertIn(
            "--psm 6",
            pytesseract.image_to_string.call_args_list[0].kwargs["config"],
        )
        self.assertIn(
            "tessedit_char_whitelist=0123456789.,MGOLER",
            pytesseract.image_to_string.call_args_list[0].kwargs["config"],
        )

    def test_reads_only_the_selected_meter_region(self):
        class Frame:
            shape = (100, 120)

        class Image:
            crop_box = None
            resize_size = None

            def convert(self, _mode):
                return self

            def crop(self, box):
                self.crop_box = box
                return self

            def filter(self, _filter):
                return self

            def resize(self, size, _resample):
                self.resize_size = size
                return self

            def point(self, _transform):
                return self

        image = Image()
        pytesseract = Mock()
        pytesseract.image_to_data.return_value = ""
        pytesseract.image_to_string.return_value = "25 G"

        with patch("PIL.Image.fromarray", return_value=image), patch(
            "PIL.ImageOps.autocontrast",
            side_effect=lambda value: value,
        ):
            text = read_ut501a_frame(
                Frame(),
                pytesseract,
                {"x": 0.25, "y": 0.1, "width": 0.5, "height": 0.8},
            )

        self.assertEqual(parse_ut501a_reading(text), 25)
        self.assertEqual(image.crop_box, (30, 10, 90, 90))
        self.assertEqual(image.resize_size, (120, 160))

    def test_prefers_rapidocr_primary_display_result(self):
        class Frame:
            shape = (100, 120)

        class Image:
            def convert(self, _mode):
                return self

            def crop(self, _region):
                return self

            def filter(self, _filter):
                return self

            def resize(self, _size, _resample):
                return self

            def point(self, _transform):
                return self

        result = SimpleNamespace(
            boxes=[
                [[10, 10], [70, 10], [70, 50], [10, 50]],
                [[72, 25], [90, 25], [90, 45], [72, 45]],
                [[10, 70], [45, 70], [45, 85], [10, 85]],
            ],
            txts=("25", "GΩ", "528"),
            scores=(0.99, 0.95, 0.9),
        )
        rapidocr = Mock(return_value=result)
        pytesseract = Mock()

        with patch("PIL.Image.fromarray", return_value=Image()), patch(
            "PIL.ImageOps.autocontrast",
            side_effect=lambda value: value,
        ):
            text = read_ut501a_frame(
                Frame(),
                pytesseract,
                rapidocr_engine=rapidocr,
            )

        self.assertEqual(text, "25 G")
        self.assertEqual(parse_ut501a_reading(text), 25)
        rapidocr.assert_called_once()
        pytesseract.image_to_data.assert_not_called()

    def test_rapidocr_uses_original_resolution_to_reduce_pi_workload(self):
        from PIL import Image as PILImage

        class Frame:
            shape = (80, 120)

        rapidocr = Mock(
            return_value=SimpleNamespace(boxes=None, txts=("25 G",), scores=(0.99,))
        )

        with patch(
            "PIL.Image.fromarray",
            return_value=PILImage.new("RGB", (120, 80), "white"),
        ):
            text = read_ut501a_frame(
                Frame(),
                Mock(),
                rapidocr_engine=rapidocr,
            )

        self.assertEqual(text, "25 G")
        self.assertEqual(rapidocr.call_args.args[0].shape, (80, 120, 3))

    def test_falls_back_to_tesseract_when_rapidocr_has_no_reading(self):
        class Frame:
            shape = (100, 120)

        class Image:
            def convert(self, _mode):
                return self

            def crop(self, _region):
                return self

            def filter(self, _filter):
                return self

            def resize(self, _size, _resample):
                return self

            def point(self, _transform):
                return self

        rapidocr = Mock(return_value=SimpleNamespace(boxes=[], txts=(), scores=()))
        pytesseract = Mock()
        pytesseract.image_to_data.return_value = ""
        pytesseract.image_to_string.return_value = "25 G"

        with patch("PIL.Image.fromarray", return_value=Image()), patch(
            "PIL.ImageOps.autocontrast",
            side_effect=lambda value: value,
        ):
            text = read_ut501a_frame(
                Frame(),
                pytesseract,
                rapidocr_engine=rapidocr,
            )

        self.assertEqual(text, "25 G")
        pytesseract.image_to_string.assert_called_once()

    def test_reads_a_value_and_unit_on_adjacent_ocr_lines(self):
        class Frame:
            shape = (100, 120)

        class Image:
            width = 100
            height = 60

            def convert(self, _mode):
                return self

            def resize(self, size, _resample):
                self.width, self.height = size
                return self

            def filter(self, _filter):
                return self

            def point(self, _transform):
                return self

        pytesseract = Mock()
        pytesseract.image_to_string.return_value = "1.25\nG"

        with patch("PIL.Image.fromarray", return_value=Image()), patch(
            "PIL.ImageOps.autocontrast",
            side_effect=lambda value: value,
        ):
            text = read_ut501a_frame(Frame(), pytesseract)

        self.assertEqual(parse_ut501a_reading(text), 1.25)

    def test_selects_largest_reading_when_meter_has_a_secondary_number(self):
        class Frame:
            shape = (100, 120)

        class Image:
            width = 100
            height = 60

            def convert(self, _mode):
                return self

            def resize(self, size, _resample):
                self.width, self.height = size
                return self

            def filter(self, _filter):
                return self

            def point(self, _transform):
                return self

        ocr_data = (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
            "left\ttop\twidth\theight\tconf\ttext\n"
            "5\t1\t1\t1\t1\t1\t100\t40\t220\t140\t95\t5.50\n"
            "5\t1\t1\t1\t1\t2\t330\t70\t45\t30\t90\tGΩ\n"
            "5\t1\t1\t1\t2\t1\t500\t170\t70\t45\t92\t528\n"
        )
        pytesseract = Mock()
        pytesseract.image_to_string.return_value = "528 G"
        pytesseract.image_to_data.return_value = ocr_data

        with patch("PIL.Image.fromarray", return_value=Image()), patch(
            "PIL.ImageOps.autocontrast",
            side_effect=lambda value: value,
        ):
            text = read_ut501a_frame(Frame(), pytesseract)

        self.assertEqual(text, "5.50 G")
        self.assertEqual(parse_ut501a_reading(text), 5.5)
        pytesseract.image_to_string.assert_not_called()

    def test_preserves_unreadable_ocr_text_for_capture_diagnostics(self):
        class Frame:
            shape = (100, 120)

        class Image:
            width = 100
            height = 60

            def convert(self, _mode):
                return self

            def resize(self, size, _resample):
                self.width, self.height = size
                return self

            def filter(self, _filter):
                return self

            def point(self, _transform):
                return self

        pytesseract = Mock()
        pytesseract.image_to_data.return_value = ""
        pytesseract.image_to_string.return_value = "5.50 G 528"

        with patch("PIL.Image.fromarray", return_value=Image()), patch(
            "PIL.ImageOps.autocontrast",
            side_effect=lambda value: value,
        ):
            text = read_ut501a_frame(Frame(), pytesseract)

        self.assertIn("5.50 G 528", text)

    def test_retries_thresholded_images_when_grayscale_ocr_is_unclear(self):
        class Frame:
            shape = (100, 120)

        class Image:
            width = 100
            height = 60

            def crop(self, _region):
                return self

            def convert(self, _mode):
                return self

            def resize(self, size, _resample):
                self.width, self.height = size
                return self

            def filter(self, _filter):
                return self

            def point(self, _transform):
                return self

        pytesseract = Mock()
        pytesseract.image_to_string.return_value = "110 M"

        with patch("PIL.Image.fromarray", return_value=Image()), patch(
            "PIL.ImageOps.autocontrast",
            side_effect=lambda value: value,
        ):
            text = read_ut501a_frame(Frame(), pytesseract)

        self.assertEqual(text, "110 M")
        self.assertEqual(pytesseract.image_to_string.call_count, 1)
        self.assertIn("--psm 11", pytesseract.image_to_data.call_args.kwargs["config"])
        self.assertIn("--psm 6", pytesseract.image_to_string.call_args.kwargs["config"])

    def test_reads_over_range_status_without_a_fixed_display_position(self):
        class Frame:
            shape = (100, 120)

        class Image:
            width = 100
            height = 60

            def convert(self, _mode):
                return self

            def resize(self, size, _resample):
                self.width, self.height = size
                return self

            def filter(self, _filter):
                return self

            def point(self, _transform):
                return self

        pytesseract = Mock()
        pytesseract.image_to_string.return_value = "OL"
        with patch("PIL.Image.fromarray", return_value=Image()), patch(
            "PIL.ImageOps.autocontrast",
            side_effect=lambda value: value,
        ):
            self.assertEqual(read_ut501a_frame(Frame(), pytesseract), "OL")

    def test_builds_record_with_raw_gohm_and_mohm_values_for_status(self):
        data = {
            "motorId": "motor-001",
            "motorName": "Pump 1",
            "motorVoltage": 480,
            "testVoltage": 1000,
            "ncAuxSafe": True,
            "zeroVoltageSafe": True,
            "employeeId": "EMP-2026-014",
            "operatorName": "Ari Tech",
            "minutes": 6,
        }
        captures = dict(zip(OCR_FIELDS, (1.25, 1.5, 1.75, 2.0, 2.25, 2.5)))

        record = build_ocr_test_record(
            data,
            captures,
            timestamp="2026-11-20T10:00:00Z",
        )

        self.assertEqual(record["source"], "ocr")
        self.assertEqual(record["measurementUnit"], "GΩ")
        self.assertEqual(record["raw_ab_GOhm"], 1.25)
        self.assertEqual(record["raw_ab"], 1250)
        self.assertEqual(record["raw_cg_GOhm"], 2.5)
        self.assertEqual(record["raw_cg"], 2500)
        self.assertEqual(record["timestamp"], "2026-11-20T10:00:00Z")
        self.assertNotIn("status", record)
        self.assertNotIn("temperatureC", record)

    def test_unitless_megohm_readings_are_saved_without_inflation(self):
        data = {
            "motorId": "motor-001",
            "motorVoltage": 480,
            "testVoltage": 1000,
            "ncAuxSafe": True,
            "zeroVoltageSafe": True,
        }
        readings_mohm = ("125", "130", "50.5", "148", "125", "130")
        captures = dict(
            zip(OCR_FIELDS, map(parse_ut501a_reading, readings_mohm))
        )

        record = build_ocr_test_record(data, captures)

        self.assertEqual(record["raw_ab_GOhm"], 0.125)
        self.assertEqual(record["raw_ab"], 125)
        self.assertEqual(record["raw_ca_GOhm"], 0.0505)
        self.assertEqual(record["raw_ca"], 50.5)

    def test_safety_failure_does_not_require_ocr_measurements(self):
        data = {
            "motorId": "motor-001",
            "motorVoltage": 480,
            "ncAuxSafe": False,
            "zeroVoltageSafe": True,
            "employeeId": "EMP-2026-014",
            "operatorName": "Ari Tech",
        }

        record = build_ocr_test_record(data, {})

        self.assertEqual(record["source"], "ocr")
        self.assertFalse(record["ncAuxSafe"])
        self.assertNotIn("raw_ab", record)

    def test_rejects_safe_test_without_all_six_captures(self):
        data = {
            "motorId": "motor-001",
            "motorVoltage": 480,
            "testVoltage": 1000,
            "ncAuxSafe": True,
            "zeroVoltageSafe": True,
        }

        with self.assertRaisesRegex(ValueError, "All six"):
            build_ocr_test_record(data, {"raw_ab": 1.25})

    def test_capture_returns_the_first_valid_reading_for_operator_review(self):
        class Clock:
            now = 0

            def monotonic(self):
                return self.now

            def sleep(self, duration):
                self.now += duration

        class Camera:
            frame = 0

            def read(self):
                self.frame += 1
                return True, self.frame

        clock = Clock()
        readings = iter(["1.0 G", "2.0 G"])
        preview_frames = []
        ocr_statuses = []
        value = capture_last_stable_reading(
            Camera(),
            lambda frame: next(readings),
            duration=2,
            sample_interval=0.25,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            preview_frame=preview_frames.append,
            ocr_executor=self.ImmediateExecutor(),
            ocr_status_callback=lambda *status: ocr_statuses.append(status),
        )

        self.assertEqual(value, 1.0)
        self.assertGreater(len(preview_frames), 0)
        self.assertEqual(ocr_statuses[0][0], "capturing")
        self.assertIn(("captured", "Captured: 1 GΩ", 1.0), ocr_statuses)

    def test_capture_ignores_unreadable_frames_and_one_numeric_outlier(self):
        class Clock:
            now = 0

            def monotonic(self):
                return self.now

            def sleep(self, duration):
                self.now += duration

        class Camera:
            frame = 0

            def read(self):
                self.frame += 1
                return True, self.frame

        clock = Clock()
        readings = iter(
            ["1.0 G", "", "1.0 G", "2.0 G", "1.0 G", "1.0 G", "1.0 G", "1.0 G"]
        )
        value = capture_last_stable_reading(
            Camera(),
            lambda frame: next(readings),
            duration=4,
            sample_interval=0.25,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            ocr_executor=self.ImmediateExecutor(),
        )

        self.assertEqual(value, 1.0)

    def test_capture_returns_at_deadline_if_ocr_is_still_running(self):
        class Clock:
            now = 0

            def monotonic(self):
                return self.now

            def sleep(self, duration):
                self.now += duration

        class Camera:
            def read(self):
                return True, object()

        class PendingExecutor:
            def __init__(self):
                self.future = Future()

            def submit(self, _function, _frame):
                return self.future

        clock = Clock()
        executor = PendingExecutor()
        with self.assertRaisesRegex(ValueError, "exceeded capture deadline"):
            capture_last_stable_reading(
                Camera(),
                lambda frame: "5.50 G",
                duration=1,
                sample_interval=0.25,
                monotonic=clock.monotonic,
                sleep=clock.sleep,
                ocr_executor=executor,
            )

        self.assertEqual(clock.now, 1)
        self.assertTrue(executor.future.cancelled())

    def test_capture_reports_repeated_over_range_status(self):
        class Clock:
            now = 0

            def monotonic(self):
                return self.now

            def sleep(self, duration):
                self.now += duration

        class Camera:
            def read(self):
                return True, None

        clock = Clock()
        with self.assertRaisesRegex(MeterReadingStatusError, "over-range"):
            capture_last_stable_reading(
                Camera(),
                lambda _frame: "OL",
                duration=2,
                sample_interval=0.25,
                monotonic=clock.monotonic,
                sleep=clock.sleep,
                ocr_executor=self.ImmediateExecutor(),
            )

    def test_capture_returns_a_reading_without_waiting_for_repeated_samples(self):
        class Clock:
            now = 0

            def monotonic(self):
                return self.now

            def sleep(self, duration):
                self.now += duration

        class Camera:
            frame = 0

            def read(self):
                self.frame += 1
                return True, self.frame

        clock = Clock()
        value = capture_last_stable_reading(
            Camera(),
            lambda _frame: "1.0 G",
            duration=2,
            sample_interval=0.25,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            ocr_executor=self.ImmediateExecutor(),
        )

        self.assertEqual(value, 1.0)


class OCRSerialFlowTests(unittest.TestCase):
    def test_acknowledges_local_queue_before_attempting_cloud_sync(self):
        events = []
        arduino = Mock()
        arduino.write.side_effect = lambda message: events.append("ack")
        queue = Mock()
        queue.enqueue.return_value = "record-001"

        with patch(
            "gateway.gatewayy.retry_pending_records",
            side_effect=lambda *args: events.append("sync"),
        ):
            record_id = _save_record(arduino, {"motorId": "motor-001"}, queue, Mock())

        self.assertEqual(record_id, "record-001")
        self.assertEqual(events, ["ack", "sync"])
        arduino.write.assert_called_once_with(b"ACK|QUEUED\n")

    def test_preview_keeps_refreshing_and_reassembles_partial_serial_lines(self):
        arduino = Mock()
        arduino.__enter__ = Mock(return_value=arduino)
        arduino.__exit__ = Mock(return_value=False)
        arduino.readline.side_effect = [
            b'{"event":"test_',
            b'cancelled"}\n',
            KeyboardInterrupt,
        ]
        serial_module = SimpleNamespace(SerialException=Exception)
        serial_module.Serial = Mock(return_value=arduino)
        camera = Mock()
        camera.read.return_value = (True, object())
        preview_frame = Mock()

        with patch("gateway.gatewayy.retry_pending_records"):
            run_ocr_gateway(
                serial_module,
                Exception,
                Mock(),
                Mock(),
                camera,
                lambda frame: "",
                preview_frame=preview_frame,
            )

        self.assertEqual(serial_module.Serial.call_args.kwargs["timeout"], 0.03)
        self.assertGreater(preview_frame.call_count, 2)

    def test_captures_six_positions_and_saves_camera_values(self):
        with tempfile.TemporaryDirectory() as directory:
            queue = TelemetryQueue(f"{directory}/telemetry.sqlite3")
            captures = dict(zip(OCR_FIELDS, (1.25, 1.5, 1.75, 2, 2.25, 2.5)))
            arduino = Mock()
            arduino.__enter__ = Mock(return_value=arduino)
            arduino.__exit__ = Mock(return_value=False)
            arduino.readline.side_effect = [
                *[
                    (
                        json.dumps({
                            "event": "ocr_capture_started",
                            "motorId": "motor-001",
                            "index": OCR_FIELDS.index(field),
                        }) + "\n"
                    ).encode()
                    for field in OCR_FIELDS
                ],
                (
                    json.dumps({
                        "motorId": "motor-001",
                        "motorName": "Pump 1",
                        "motorVoltage": 480,
                        "testVoltage": 1000,
                        "ncAuxSafe": True,
                        "zeroVoltageSafe": True,
                        "employeeId": "EMP-2026-014",
                        "operatorName": "Ari Tech",
                        "minutes": 6,
                    }) + "\n"
                ).encode(),
                KeyboardInterrupt,
            ]
            serial_module = SimpleNamespace(SerialException=Exception)
            serial_module.Serial = Mock(return_value=arduino)
            session = Mock()

            with patch("gateway.time.sleep"), patch(
                "gateway.capture_last_stable_reading",
                side_effect=[captures[field] for field in OCR_FIELDS],
            ):
                run_ocr_gateway(
                    serial_module,
                    Exception,
                    session,
                    queue,
                    Mock(),
                    lambda frame: "",
                )

            responses = b"".join(call.args[0] for call in arduino.write.call_args_list)
            for index, field in enumerate(OCR_FIELDS):
                value = captures[field]
                self.assertIn(f"OCR_RESULT|{index}|{value:.6f}\n".encode(), responses)
            self.assertIn(b"ACK|QUEUED\n", responses)

            history_payload = session.put.call_args_list[-1].kwargs["json"]
            for field, value in captures.items():
                self.assertEqual(history_payload[f"{field}_GOhm"], value)
                self.assertEqual(history_payload[field], value * 1000)
            self.assertEqual(history_payload["employeeId"], "EMP-2026-014")
            self.assertEqual(queue.pending_records(), [])

    def test_failed_ocr_capture_returns_error_without_a_value(self):
        arduino = Mock()
        pending = {
            "motorId": "motor-001",
            "captured": {},
        }
        message = {
            "event": "ocr_capture_started",
            "motorId": "motor-001",
            "index": 0,
        }

        with patch(
            "gateway.capture_last_stable_reading",
            side_effect=ValueError("No stable value"),
        ):
            result = _handle_capture_event(
                arduino,
                message,
                pending,
                Mock(),
                lambda frame: "",
            )

        self.assertIs(result, pending)
        arduino.write.assert_called_once_with(b"OCR_ERROR|0\n")
        self.assertEqual(pending["captured"], {})

    def test_non_numeric_meter_status_is_sent_to_the_arduino(self):
        arduino = Mock()
        pending = {
            "motorId": "motor-001",
            "captured": {},
        }
        message = {
            "event": "ocr_capture_started",
            "motorId": "motor-001",
            "index": 0,
        }

        with patch(
            "gateway.capture_last_stable_reading",
            side_effect=MeterReadingStatusError("OL"),
        ):
            _handle_capture_event(
                arduino,
                message,
                pending,
                Mock(),
                lambda frame: "",
            )

        arduino.write.assert_called_once_with(b"OCR_ERROR|0|OVER_RANGE\n")
        self.assertEqual(pending["captured"], {})


if __name__ == "__main__":
    unittest.main()
