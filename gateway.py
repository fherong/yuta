import csv
import io
import json
import math
import os
import re
import sqlite3
import statistics
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from camera_preview import CameraPreviewServer
import gatewayy


SERIAL_PORT = gatewayy.SERIAL_PORT
BAUD_RATE = gatewayy.BAUD_RATE
CAMERA_WEB_HOST = os.getenv("CAMERA_WEB_HOST", "0.0.0.0")
CAMERA_WEB_PORT = int(os.getenv("CAMERA_WEB_PORT", "8080"))
OCR_REGION_PATH = os.getenv(
    "YUTA_OCR_REGION_PATH",
    os.path.expanduser("~/.local/share/yuta-gateway/ocr-region.json"),
)
OCR_TEST_SECONDS = 60
OCR_TESSERACT_TIMEOUT_SECONDS = 4.0
OCR_SAMPLE_INTERVAL = 0.5
OCR_STABLE_SAMPLES = 3
OCR_STABLE_WINDOW = 8
OCR_STABILITY_TOLERANCE = 0.005
OCR_FIELDS = (
    "raw_ab",
    "raw_bc",
    "raw_ca",
    "raw_ag",
    "raw_bg",
    "raw_cg",
)
OCR_REGION_RIGHT_PADDING = 0.20
DEFAULT_OCR_UNIT = "G"
OCR_NUMBER_PATTERN = re.compile(r"(?<![\d.])(?:\d+(?:\.\d*)?|\.\d+)(?![\d.])")
OCR_UNIT_PATTERN = re.compile(r"[MG]", re.IGNORECASE)
OCR_STATUS_PATTERN = re.compile(r"(OL|0L|OVERLOAD|ERR|ERROR)(?:[MG])?")


class MeterReadingStatusError(ValueError):
    def __init__(self, status):
        self.status = status
        self.error_code = "OVER_RANGE" if status == "OL" else "METER_ERROR"
        if status == "OL":
            message = "UT501A displays OL (over-range); no numeric resistance was captured"
        else:
            message = f"UT501A displays {status}; no numeric resistance was captured"
        super().__init__(message)


def open_usb_camera(cv2_module, device=None):
    configured_device = str(
        device if device is not None else os.getenv("CAMERA_DEVICE", "0")
    ).strip()
    if not configured_device:
        raise ValueError("CAMERA_DEVICE must be a camera index or device path")

    camera_source = int(configured_device) if configured_device.isdecimal() else configured_device
    camera = cv2_module.VideoCapture(camera_source)
    if not camera.isOpened():
        camera.release()
        raise RuntimeError(
            f"Could not open USB camera {configured_device}; "
            "set CAMERA_DEVICE to its index or device path"
        )
    return camera


class PiCameraCapture:
    def __init__(self, camera):
        self._camera = camera

    def capture_array(self):
        return self._camera.capture_array()

    def read(self):
        frame = self.capture_array()
        return frame is not None, frame

    def release(self):
        self._camera.stop()
        self._camera.close()


def open_picamera2_camera():
    try:
        from picamera2 import Picamera2
    except ImportError as error:
        raise RuntimeError(
            "Picamera2 is not available to this Python; install python3-picamera2 "
            "and use a virtual environment with system site packages"
        ) from error

    camera = Picamera2()
    camera.configure(
        camera.create_video_configuration(
            main={"format": "RGB888", "size": (1280, 720)},
        )
    )
    camera.start()
    camera_controls = getattr(camera, "camera_controls", {})
    if isinstance(camera_controls, dict) and "AfMode" in camera_controls:
        try:
            from libcamera import controls

            camera.set_controls({"AfMode": controls.AfModeEnum.Continuous})
            print("Camera continuous autofocus enabled")
        except Exception as error:
            print(f"Camera autofocus unavailable; check focus manually: {error}")
    else:
        print("Camera has no autofocus control; check focus manually")
    return PiCameraCapture(camera)


def open_camera(cv2_module, backend=None, device=None):
    configured_backend = str(
        backend if backend is not None else os.getenv("CAMERA_BACKEND", "picamera2")
    ).strip().lower()
    if configured_backend == "picamera2":
        return open_picamera2_camera()
    if configured_backend == "usb":
        return open_usb_camera(cv2_module, device)
    raise ValueError("CAMERA_BACKEND must be 'picamera2' or 'usb'")


def parse_ut501a_reading(text):
    if not isinstance(text, str):
        raise ValueError("OCR output must be text")

    normalized_status = re.sub(r"[^A-Z0-9]", "", text.upper())
    status_match = OCR_STATUS_PATTERN.fullmatch(normalized_status)
    if status_match:
        status = "OL" if status_match.group(1) in ("OL", "0L", "OVERLOAD") else "ERR"
        raise MeterReadingStatusError(status)

    matches = OCR_NUMBER_PATTERN.findall(text.replace(",", "."))
    if len(matches) != 1:
        raise ValueError("OCR did not identify exactly one resistance value")
    units = OCR_UNIT_PATTERN.findall(text)
    if len(units) > 1:
        raise ValueError("OCR identified multiple resistance units")

    value = float(matches[0])
    if not math.isfinite(value) or value < 0:
        raise ValueError("OCR resistance must be a finite non-negative number")
    unit = units[0].upper() if units else DEFAULT_OCR_UNIT
    return value / 1000 if unit == "M" else value


def _ocr_digit_signature(text):
    numbers = OCR_NUMBER_PATTERN.findall(text.replace(",", "."))
    if len(numbers) != 1:
        return None
    units = OCR_UNIT_PATTERN.findall(text)
    if len(units) > 1:
        return None
    return (
        numbers[0].replace(".", ""),
        units[0].upper() if units else DEFAULT_OCR_UNIT,
    )


def _ocr_has_decimal(text):
    numbers = OCR_NUMBER_PATTERN.findall(text.replace(",", "."))
    return len(numbers) == 1 and "." in numbers[0]


def _ocr_needs_decimal_retry(text):
    numbers = OCR_NUMBER_PATTERN.findall(text.replace(",", "."))
    if len(numbers) != 1 or "." in numbers[0]:
        return False
    units = OCR_UNIT_PATTERN.findall(text)
    digit_count = sum(character.isdigit() for character in numbers[0])
    return not units or digit_count >= 3


def _reconcile_ocr_readings(rapid_reading, tesseract_reading):
    if not rapid_reading:
        return tesseract_reading
    if not tesseract_reading:
        return rapid_reading

    rapid_value = parse_ut501a_reading(rapid_reading)
    tesseract_value = parse_ut501a_reading(tesseract_reading)
    tolerance = max(0.0001, abs(rapid_value) * OCR_STABILITY_TOLERANCE)
    same_number = _ocr_digit_signature(rapid_reading) == _ocr_digit_signature(
        tesseract_reading
    )
    values_agree = abs(rapid_value - tesseract_value) <= tolerance

    if same_number or values_agree:
        if _ocr_has_decimal(tesseract_reading) and not _ocr_has_decimal(rapid_reading):
            return tesseract_reading
        return rapid_reading
    return None


def _read_primary_display_reading(ocr_data):
    if not isinstance(ocr_data, str):
        return None

    numeric_words = []
    unit_words = []
    for row in csv.DictReader(ocr_data.splitlines(), delimiter="\t"):
        text = row.get("text", "").strip()
        if not text:
            continue
        try:
            bounds = {
                "left": int(row["left"]),
                "top": int(row["top"]),
                "width": int(row["width"]),
                "height": int(row["height"]),
            }
        except (KeyError, ValueError):
            continue

        for word in text.split():
            numbers = OCR_NUMBER_PATTERN.findall(word.replace(",", "."))
            units = OCR_UNIT_PATTERN.findall(word)
            if len(numbers) == 1:
                numeric_words.append(
                    {
                        **bounds,
                        "number": numbers[0],
                        "line": row.get("line_num"),
                    }
                )
            if len(units) == 1:
                unit_words.append(
                    {
                        **bounds,
                        "unit": units[0],
                        "line": row.get("line_num"),
                    }
                )

    if not numeric_words or not unit_words:
        return None

    number = max(
        numeric_words,
        key=lambda word: (word["height"], word["width"]),
    )

    def distance(unit):
        horizontal_gap = max(
            0,
            unit["left"] - (number["left"] + number["width"]),
            number["left"] - (unit["left"] + unit["width"]),
        )
        vertical_gap = max(
            0,
            unit["top"] - (number["top"] + number["height"]),
            number["top"] - (unit["top"] + unit["height"]),
        )
        return math.hypot(horizontal_gap, vertical_gap)

    same_line_units = [
        unit for unit in unit_words if unit["line"] == number["line"]
    ]
    unit = min(same_line_units or unit_words, key=distance)
    if not same_line_units and distance(unit) > max(50, number["height"] * 3):
        return None

    candidate = f"{number['number']} {unit['unit']}"
    try:
        parse_ut501a_reading(candidate)
    except ValueError:
        return None
    return candidate


def _read_rapidocr_display_reading(ocr_result):
    output = ocr_result
    if isinstance(output, tuple):
        output = next(
            (
                item
                for item in output
                if getattr(item, "txts", None) is not None
            ),
            output,
        )

    texts = getattr(output, "txts", None)
    boxes = getattr(output, "boxes", None)
    if isinstance(output, tuple):
        # RapidOCR 2.x returns (boxes, texts, timing), while newer releases
        # return an object with .boxes and .txts.
        sequence_texts = next(
            (
                item
                for item in output
                if isinstance(item, (list, tuple))
                and item
                and all(isinstance(text, str) for text in item)
            ),
            None,
        )
        if sequence_texts is not None:
            texts = sequence_texts
            boxes = next(
                (
                    item
                    for item in output
                    if item is not sequence_texts
                    and isinstance(item, (list, tuple))
                    and len(item) == len(sequence_texts)
                ),
                boxes,
            )

    if not texts:
        return None
    if isinstance(texts, str):
        texts = (texts,)

    tsv = io.StringIO()
    writer = csv.writer(tsv, delimiter="\t")
    writer.writerow(
        (
            "level",
            "page_num",
            "block_num",
            "par_num",
            "line_num",
            "word_num",
            "left",
            "top",
            "width",
            "height",
            "conf",
            "text",
        )
    )
    if boxes is not None:
        for index, (text, box) in enumerate(zip(texts, boxes), start=1):
            if not isinstance(text, str) or not text.strip():
                continue
            try:
                points = list(box)
                xs = [float(point[0]) for point in points]
                ys = [float(point[1]) for point in points]
                left, top = round(min(xs)), round(min(ys))
                width = round(max(xs)) - left
                height = round(max(ys)) - top
            except (IndexError, TypeError, ValueError, OverflowError):
                continue
            if width <= 0 or height <= 0:
                continue
            writer.writerow(
                (5, 1, 1, 1, 1, index, left, top, width, height, 100, text)
            )

    display_reading = _read_primary_display_reading(tsv.getvalue())
    if display_reading:
        return display_reading

    combined_text = " ".join(text.strip() for text in texts if isinstance(text, str))
    try:
        parse_ut501a_reading(combined_text)
    except MeterReadingStatusError as error:
        return error.status
    except ValueError:
        return None
    return combined_text


def read_ut501a_frame(
    frame,
    pytesseract_module,
    ocr_region=None,
    rapidocr_engine=None,
):
    if frame is None or not hasattr(frame, "shape") or len(frame.shape) < 2:
        raise ValueError("Camera returned an invalid frame")

    from PIL import Image, ImageFilter, ImageOps

    height, width = frame.shape[:2]
    if height <= 0 or width <= 0:
        raise ValueError("Camera frame is too small for OCR")

    if len(frame.shape) == 3 and frame.shape[2] == 3:
        frame = frame[:, :, ::-1].copy()
    image = Image.fromarray(frame).convert("L")
    if ocr_region is not None:
        left = round(ocr_region["x"] * width)
        top = round(ocr_region["y"] * height)
        right = round(
            min(
                1.0,
                ocr_region["x"]
                + ocr_region["width"]
                + OCR_REGION_RIGHT_PADDING,
            )
            * width
        )
        bottom = round((ocr_region["y"] + ocr_region["height"]) * height)
        right = min(width, max(left + 1, right))
        bottom = min(height, max(top + 1, bottom))
        image = image.crop(
            (left, top, right, bottom)
        )
        width, height = right - left, bottom - top
    image = ImageOps.autocontrast(image)
    sharpened = image.filter(
        ImageFilter.UnsharpMask(radius=1.5, percent=150, threshold=3)
    )
    resampling = getattr(Image, "Resampling", Image)
    enlarged = sharpened.resize(
        (width * 2, height * 2),
        resampling.LANCZOS,
    )
    thresholded = enlarged.point(lambda pixel: 255 if pixel > 120 else 0)
    ocr_diagnostics = []
    rapid_reading = None
    if rapidocr_engine is not None:
        try:
            import numpy

            rapidocr_result = rapidocr_engine(
                numpy.asarray(sharpened.convert("RGB"))
            )
        except Exception as error:
            ocr_diagnostics.append(f"RapidOCR error={error}")
        else:
            rapid_reading = _read_rapidocr_display_reading(rapidocr_result)
            if rapid_reading:
                try:
                    parse_ut501a_reading(rapid_reading)
                except MeterReadingStatusError as error:
                    return error.status
                except ValueError:
                    pass
                else:
                    if _ocr_has_decimal(rapid_reading):
                        return rapid_reading
                    first_rapid_reading = rapid_reading
                    if not _ocr_needs_decimal_retry(first_rapid_reading):
                        return first_rapid_reading
                    # Decimal points can disappear at the camera's native
                    # resolution. Re-read a larger version before accepting
                    # an integer-looking token.
                    try:
                        enlarged_rapid_result = rapidocr_engine(
                            numpy.asarray(enlarged.convert("RGB"))
                        )
                    except Exception as error:
                        ocr_diagnostics.append(f"RapidOCR enlarged error={error}")
                    else:
                        enlarged_rapid_reading = _read_rapidocr_display_reading(
                            enlarged_rapid_result
                        )
                        if enlarged_rapid_reading:
                            try:
                                parse_ut501a_reading(enlarged_rapid_reading)
                            except (MeterReadingStatusError, ValueError):
                                pass
                            else:
                                if (
                                    _ocr_has_decimal(enlarged_rapid_reading)
                                    and _ocr_digit_signature(enlarged_rapid_reading)
                                    == _ocr_digit_signature(first_rapid_reading)
                                ):
                                    return enlarged_rapid_reading
                                ocr_diagnostics.append(
                                    f"RapidOCR enlarged={enlarged_rapid_reading}"
                                )
                    if rapid_reading is None:
                        rapid_reading = first_rapid_reading

            rapid_output = (
                rapidocr_result[0]
                if isinstance(rapidocr_result, tuple) and rapidocr_result
                else rapidocr_result
            )
            rapid_texts = getattr(rapid_output, "txts", None)
            if not rapid_texts and isinstance(rapidocr_result, tuple):
                rapid_texts = next(
                    (
                        item
                        for item in rapidocr_result
                        if isinstance(item, (list, tuple))
                        and item
                        and all(isinstance(text, str) for text in item)
                    ),
                    None,
                )
            if rapid_texts:
                ocr_diagnostics.append(
                    "RapidOCR=" + " ".join(str(text) for text in rapid_texts)[:200]
                )
            else:
                ocr_diagnostics.append("RapidOCR=no text recognized")

    try:
        ocr_data = pytesseract_module.image_to_data(
            enlarged,
            config=(
                "--psm 11 "
                "-c tessedit_char_whitelist=0123456789.,MGOLER"
            ),
            timeout=OCR_TESSERACT_TIMEOUT_SECONDS,
        )
    except Exception as error:
        ocr_data = ""
        ocr_diagnostics.append(f"data timeout/error={error}")

    display_reading = _read_primary_display_reading(ocr_data)
    if display_reading:
        reconciled_reading = _reconcile_ocr_readings(
            rapid_reading,
            display_reading,
        )
        if reconciled_reading:
            return reconciled_reading
        ocr_diagnostics.append(
            f"OCR disagreement: RapidOCR={rapid_reading}; Tesseract={display_reading}"
        )

    if isinstance(ocr_data, str):
        data_words = [
            row.get("text", "").strip()
            for row in csv.DictReader(ocr_data.splitlines(), delimiter="\t")
            if row.get("text", "").strip()
        ]
        if data_words:
            ocr_diagnostics.append("data=" + " ".join(data_words))

    readings = []
    statuses = []
    try:
        text = pytesseract_module.image_to_string(
            thresholded,
            config=(
                "--psm 6 "
                "-c tessedit_char_whitelist=0123456789.,MGOLER"
            ),
            timeout=OCR_TESSERACT_TIMEOUT_SECONDS,
        )
    except Exception as error:
        ocr_diagnostics.append(f"text timeout/error={error}")
        text = ""

    if text.strip():
        ocr_diagnostics.append("text=" + " ".join(text.split()))
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    candidates = lines + [
        f"{lines[index]} {lines[index + 1]}"
        for index in range(len(lines) - 1)
    ]
    for candidate in candidates:
        try:
            value_gohm = parse_ut501a_reading(candidate)
        except MeterReadingStatusError as error:
            statuses.append(error.status)
        except ValueError:
            continue
        else:
            readings.append((value_gohm, candidate))

    if statuses:
        status = max(set(statuses), key=statuses.count)
        if statuses.count(status) >= 2 or not readings:
            return status

    if readings:
        best_cluster = []
        tied_clusters = False
        for value, _ in readings:
            tolerance = max(0.0001, abs(value) * OCR_STABILITY_TOLERANCE)
            cluster = [
                reading
                for reading in readings
                if abs(reading[0] - value) <= tolerance
            ]
            if len(cluster) > len(best_cluster):
                best_cluster = cluster
                tied_clusters = False
            elif len(cluster) == len(best_cluster) and cluster != best_cluster:
                tied_clusters = True
        if best_cluster and not tied_clusters:
            tesseract_reading = best_cluster[-1][1]
            reconciled_reading = _reconcile_ocr_readings(
                rapid_reading,
                tesseract_reading,
            )
            if reconciled_reading:
                return reconciled_reading
            ocr_diagnostics.append(
                f"OCR disagreement: RapidOCR={rapid_reading}; "
                f"Tesseract={tesseract_reading}"
            )

    if rapid_reading:
        if not any("OCR disagreement:" in item for item in ocr_diagnostics):
            return rapid_reading

    if ocr_diagnostics:
        return "RAW OCR: " + " | ".join(ocr_diagnostics)[:400]
    return ""


def capture_last_stable_reading(
    camera,
    image_to_text,
    duration=OCR_TEST_SECONDS,
    sample_interval=OCR_SAMPLE_INTERVAL,
    monotonic=time.monotonic,
    sleep=time.sleep,
    preview_frame=None,
    ocr_executor=None,
    ocr_status_callback=None,
):
    deadline = monotonic() + duration
    samples = deque(maxlen=OCR_STABLE_WINDOW)
    latest_stable = None
    last_status = None
    status_count = 0
    readable_count = 0
    unreadable_count = 0
    last_ocr_output = ""
    final_sample_timed_out = False
    owns_executor = ocr_executor is None
    executor = ocr_executor or ThreadPoolExecutor(max_workers=1)
    ocr_future = None
    next_sample = monotonic()

    def publish_status(phase, message, value_gohm=None):
        if ocr_status_callback is not None:
            ocr_status_callback(phase, message, value_gohm)

    def consume_ocr_result(future):
        nonlocal latest_stable, last_status, status_count
        nonlocal readable_count, unreadable_count, last_ocr_output
        ocr_output = future.result()
        last_ocr_output = str(ocr_output).strip()[:240]
        print(f"[OCR DEBUG] Raw output: {last_ocr_output!r}")
        try:
            value = parse_ut501a_reading(ocr_output)
        except MeterReadingStatusError as error:
            samples.clear()
            latest_stable = None
            publish_status(
                "unreadable",
                f"Meter displays {error.status}; no numeric value captured",
            )
            if error.status == last_status:
                status_count += 1
            else:
                last_status = error.status
                status_count = 1
            if status_count >= 2:
                raise error
        except ValueError:
            unreadable_count += 1
            detail = last_ocr_output or "No text recognized"
            publish_status("unreadable", f"Unreadable: {detail}")
            return
        else:
            readable_count += 1
            publish_status(
                "candidate",
                f"Candidate (not saved): {last_ocr_output}",
                value,
            )
            last_status = None
            status_count = 0
            samples.append(value)
            tolerance = max(0.0001, abs(value) * OCR_STABILITY_TOLERANCE)
            matching_samples = [
                sample for sample in samples if abs(sample - value) <= tolerance
            ]
            if len(matching_samples) >= OCR_STABLE_SAMPLES:
                latest_stable = statistics.median(matching_samples)
                publish_status(
                    "captured",
                    f"Captured: {latest_stable:g} GΩ",
                    latest_stable,
                )

    publish_status("capturing", "Looking for a stable reading")
    try:
        while monotonic() < deadline:
            if hasattr(camera, "capture_array"):
                frame = camera.capture_array()
            else:
                success, frame = camera.read()
                if not success:
                    raise RuntimeError("Unable to read a frame from the USB camera")

            if preview_frame is not None:
                preview_frame(frame)

            now = monotonic()
            if ocr_future is not None and ocr_future.done():
                consume_ocr_result(ocr_future)
                ocr_future = None
                next_sample = now + sample_interval

            if ocr_future is None and now >= next_sample:
                ocr_future = executor.submit(image_to_text, frame)

            # Keep the live preview responsive without encoding frames as fast
            # as the loop can run. The OCR worker samples independently at
            # sample_interval, so 10 fps is enough for the preview and leaves
            # more CPU for image processing on the Pi.
            poll_interval = 0.1 if preview_frame is not None else sample_interval
            sleep(min(poll_interval, max(0, deadline - monotonic())))

        if ocr_future is not None:
            if ocr_future.done():
                consume_ocr_result(ocr_future)
            else:
                ocr_future.cancel()
                final_sample_timed_out = True
                unreadable_count += 1
                publish_status(
                    "unreadable",
                    "OCR sample exceeded capture deadline",
                )
    finally:
        if owns_executor:
            executor.shutdown(wait=False, cancel_futures=True)

    if latest_stable is None:
        publish_status("failed", "Not captured: no stable reading")
        print(f"[OCR DEBUG] Readable samples: {readable_count}")
        print(f"[OCR DEBUG] Unreadable samples: {unreadable_count}")
        print(f"[OCR DEBUG] Recent readings: {list(samples)}")
        details = (
            f"{readable_count} readable and {unreadable_count} unreadable OCR samples"
        )
        if samples:
            details += f"; recent readings: {list(samples)}"
        if last_ocr_output:
            details += f"; last OCR text: {last_ocr_output!r}"
        if final_sample_timed_out:
            details += "; final OCR sample was still running at the deadline"
        raise ValueError(
            "No stable UT501A resistance reading was detected during the test "
            f"({details})"
        )
    return latest_stable


def build_ocr_test_record(data, captured_values, timestamp=None):
    if not isinstance(data, dict):
        raise ValueError("Arduino message must be a JSON object")

    required = ("motorId", "motorVoltage", "ncAuxSafe", "zeroVoltageSafe")
    missing = [field for field in required if field not in data]
    if missing:
        raise ValueError(f"Missing required field(s): {', '.join(missing)}")

    motor_id = data["motorId"]
    if not isinstance(motor_id, str) or not motor_id.strip():
        raise ValueError("motorId must be a non-empty string")
    for field in ("ncAuxSafe", "zeroVoltageSafe"):
        if not isinstance(data[field], bool):
            raise ValueError(f"{field} must be a JSON boolean")

    record_data = dict(data)
    record_data["source"] = "ocr"
    record_data["measurementType"] = "insulationResistance"
    record_data["measurementUnit"] = "GΩ"
    record = gatewayy.build_log_record(record_data)
    if timestamp is not None:
        record["timestamp"] = timestamp

    if not data["ncAuxSafe"] or not data["zeroVoltageSafe"]:
        return record

    if "testVoltage" not in data:
        raise ValueError("Missing required field(s): testVoltage")
    try:
        test_voltage = float(data["testVoltage"])
        motor_voltage = float(data["motorVoltage"])
    except (TypeError, ValueError):
        raise ValueError("testVoltage and motorVoltage must be finite numbers") from None
    if (
        not math.isfinite(test_voltage)
        or test_voltage <= 0
        or not math.isfinite(motor_voltage)
        or motor_voltage <= 0
    ):
        raise ValueError("testVoltage and motorVoltage must be greater than zero")

    if not isinstance(captured_values, dict) or set(captured_values) != set(OCR_FIELDS):
        raise ValueError("All six stable OCR readings are required")

    for field in OCR_FIELDS:
        value_gohm = captured_values[field]
        if isinstance(value_gohm, bool):
            raise ValueError(f"{field} OCR reading must be a finite number")
        try:
            value_gohm = float(value_gohm)
        except (TypeError, ValueError):
            raise ValueError(f"{field} OCR reading must be a finite number") from None
        value_mohm = value_gohm * 1000
        if not math.isfinite(value_gohm) or value_gohm < 0 or not math.isfinite(value_mohm):
            raise ValueError(f"{field} OCR reading must be finite and non-negative")
        record[f"{field}_GOhm"] = value_gohm
        record[field] = value_mohm

    return record


def _write_capture_result(arduino, index, value=None, error_code=None):
    if value is None:
        suffix = f"|{error_code}" if error_code else ""
        line = f"OCR_ERROR|{index}{suffix}\n"
    else:
        line = f"OCR_RESULT|{index}|{value:.6f}\n"
    arduino.write(line.encode("ascii"))
    arduino.flush()


def _save_record(arduino, record, queue, session):
    record_id = queue.enqueue(record)
    gatewayy.send_ack(arduino, "QUEUED")
    gatewayy.retry_pending_records(queue, session)
    return record_id


def _handle_capture_event(
    arduino,
    message,
    pending_test,
    camera,
    image_to_text,
    preview_frame=None,
    ocr_status_callback=None,
):
    index = message.get("index")
    motor_id = message.get("motorId")
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(OCR_FIELDS):
        if pending_test is None:
            expected_index = 0
        else:
            expected_index = len(pending_test["captured"])
            if expected_index >= len(OCR_FIELDS):
                print("Ignoring OCR capture event after all six positions were captured")
                return pending_test
        _write_capture_result(arduino, expected_index)
        print(f"Ignoring OCR start event with unsupported index: {index}")
        return pending_test
    field = OCR_FIELDS[index]
    if not isinstance(motor_id, str) or not motor_id.strip():
        _write_capture_result(arduino, index)
        print("Ignoring OCR start event without a valid motorId")
        return pending_test

    if pending_test is None:
        if index != 0:
            _write_capture_result(arduino, index)
            print("OCR capture sequence must start with raw_ab")
            return None
        pending_test = {"motorId": motor_id.strip(), "captured": {}}

    if pending_test["motorId"] != motor_id.strip():
        _write_capture_result(arduino, index)
        print("OCR capture motorId changed before the test completed")
        return pending_test

    next_index = len(pending_test["captured"])
    if next_index >= len(OCR_FIELDS) or field != OCR_FIELDS[next_index]:
        _write_capture_result(arduino, index)
        print(f"OCR capture out of order: expected {OCR_FIELDS[next_index] if next_index < len(OCR_FIELDS) else 'test result'}")
        return pending_test

    print(
        f"Capturing {field} for motor {motor_id}; "
        f"camera window is {OCR_TEST_SECONDS} seconds..."
    )
    try:
        value_gohm = capture_last_stable_reading(
            camera,
            image_to_text,
            preview_frame=preview_frame,
            ocr_status_callback=ocr_status_callback,
        )
    except Exception as error:
        if ocr_status_callback is not None:
            ocr_status_callback("failed", f"Not captured: {error}")
        error_code = (
            error.error_code
            if isinstance(error, MeterReadingStatusError)
            else None
        )
        _write_capture_result(arduino, index, error_code=error_code)
        print(f"OCR capture failed for {field}: {error}")
        return pending_test

    pending_test["captured"][field] = value_gohm
    _write_capture_result(arduino, index, value_gohm)
    print(f"Captured final stable {field}: {value_gohm:g} GΩ")
    return pending_test


def _handle_capture_override(message, pending_test, ocr_status_callback=None):
    if not isinstance(pending_test, dict):
        print("Ignoring OCR correction without an active test")
        return pending_test

    index = message.get("index")
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(OCR_FIELDS):
        print(f"Ignoring OCR correction with invalid index: {index}")
        return pending_test

    motor_id = message.get("motorId")
    if not isinstance(motor_id, str) or motor_id.strip() != pending_test.get("motorId"):
        print("Ignoring OCR correction for a different motor")
        return pending_test

    captured = pending_test.get("captured")
    if not isinstance(captured, dict) or index != len(captured) - 1:
        print("Ignoring OCR correction outside the current measurement review")
        return pending_test

    value = message.get("value")
    if isinstance(value, bool):
        print("Ignoring non-numeric OCR correction")
        return pending_test
    try:
        value = float(value)
    except (TypeError, ValueError):
        print("Ignoring non-numeric OCR correction")
        return pending_test
    if not math.isfinite(value) or value < 0:
        print("Ignoring invalid OCR correction value")
        return pending_test

    field = OCR_FIELDS[index]
    captured[field] = value
    if ocr_status_callback is not None:
        ocr_status_callback("captured", f"Operator confirmed: {value:g} GΩ", value)
    print(f"Operator corrected {field} to {value:g} GΩ")
    return pending_test


def _wait_with_camera_preview(camera, preview_frame, duration):
    if preview_frame is None:
        time.sleep(duration)
        return

    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        success, frame = camera.read()
        if success:
            preview_frame(frame)
        time.sleep(min(0.01, max(0, deadline - time.monotonic())))


def run_ocr_gateway(
    serial_module,
    request_exception,
    session,
    queue,
    camera,
    image_to_text,
    motor_session=None,
    preview_frame=None,
    ocr_status_callback=None,
):
    pending_test = None
    next_retry = 0

    try:
        while True:
            if preview_frame is not None:
                success, frame = camera.read()
                if success:
                    preview_frame(frame)
            if time.monotonic() >= next_retry:
                gatewayy.retry_pending_records(queue, session)
                next_retry = time.monotonic() + gatewayy.QUEUE_RETRY_INTERVAL

            try:
                serial_timeout = 0.03 if preview_frame is not None else gatewayy.SERIAL_TIMEOUT
                with serial_module.Serial(
                    SERIAL_PORT,
                    BAUD_RATE,
                    timeout=serial_timeout,
                ) as arduino:
                    _wait_with_camera_preview(camera, preview_frame, 2)
                    print(f"Connected to Arduino on {SERIAL_PORT} at {BAUD_RATE} baud")
                    print("Waiting for OCR capture events from the Arduino...")
                    serial_buffer = bytearray()

                    while True:
                        if b"\n" not in serial_buffer:
                            serial_buffer.extend(arduino.readline())
                            if (
                                b"\n" not in serial_buffer
                                and len(serial_buffer) > 4096
                            ):
                                print("Discarding oversized incomplete Arduino message")
                                serial_buffer.clear()
                            if b"\n" not in serial_buffer:
                                if preview_frame is not None:
                                    success, frame = camera.read()
                                    if success:
                                        preview_frame(frame)
                                if time.monotonic() >= next_retry:
                                    gatewayy.retry_pending_records(queue, session)
                                    next_retry = time.monotonic() + gatewayy.QUEUE_RETRY_INTERVAL
                                continue

                        raw_line, _, remainder = serial_buffer.partition(b"\n")
                        serial_buffer = bytearray(remainder)
                        if preview_frame is not None:
                            success, frame = camera.read()
                            if success:
                                preview_frame(frame)
                        if time.monotonic() >= next_retry:
                            gatewayy.retry_pending_records(queue, session)
                            next_retry = time.monotonic() + gatewayy.QUEUE_RETRY_INTERVAL

                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue

                        if line == "SHUTDOWN":
                            gatewayy.request_pi_shutdown(arduino)
                            continue

                        if line == "LIST?":
                            try:
                                gatewayy.send_motor_list(
                                    arduino,
                                    motor_session or session,
                                    queue,
                                )
                            except request_exception as error:
                                print(f"Firebase motor retrieval failed: {error}")
                                arduino.write(b"END\n")
                                arduino.flush()
                            continue

                        if line == "EMPLOYEES?":
                            try:
                                gatewayy.send_employee_list(arduino, session, queue)
                            except request_exception as error:
                                print(f"Firebase employee retrieval failed: {error}")
                                arduino.write(b"EMPLOYEE_ERROR|UNAVAILABLE\nEND\n")
                                arduino.flush()
                            continue

                        if line.startswith("LOGIN|"):
                            parts = line.split("|", 2)
                            authenticated = False
                            if len(parts) == 3:
                                try:
                                    authenticated = gatewayy.authenticate_employee(
                                        parts[1],
                                        parts[2],
                                        session,
                                        queue,
                                    )
                                except request_exception as error:
                                    print(f"Employee authentication failed: {error}")
                            arduino.write(
                                b"LOGIN|OK\n" if authenticated else b"LOGIN|ERROR\n"
                            )
                            arduino.flush()
                            continue

                        try:
                            message = json.loads(line)
                        except json.JSONDecodeError:
                            print(f"Ignoring Arduino output: {line}")
                            continue
                        if not isinstance(message, dict):
                            continue

                        event = message.get("event")
                        if event == "test_cancelled":
                            pending_test = None
                            print("OCR test cancelled by Arduino")
                            continue
                        if event == "ocr_capture_started":
                            pending_test = _handle_capture_event(
                                arduino,
                                message,
                                pending_test,
                                camera,
                                image_to_text,
                                preview_frame,
                                ocr_status_callback,
                            )
                            continue
                        if event == "ocr_capture_override":
                            pending_test = _handle_capture_override(
                                message,
                                pending_test,
                                ocr_status_callback,
                            )
                            continue
                        if event is not None:
                            print(f"Ignoring unsupported Arduino event: {event}")
                            continue

                        try:
                            if message.get("ncAuxSafe") is False or message.get("zeroVoltageSafe") is False:
                                record = build_ocr_test_record(message, {})
                                _save_record(arduino, record, queue, session)
                                pending_test = None
                                print(f"Saved safety failure for motor {record['motorId']}")
                                continue

                            if pending_test is None:
                                raise ValueError("Arduino result arrived without OCR captures")
                            if message.get("motorId") != pending_test["motorId"]:
                                raise ValueError("Arduino result motorId does not match OCR captures")

                            record = build_ocr_test_record(
                                message,
                                pending_test["captured"],
                            )
                            _save_record(arduino, record, queue, session)
                            pending_test = None
                            print(
                                f"Saved six OCR readings for motor {record['motorId']} "
                                "to the local queue"
                            )
                        except (ValueError, sqlite3.Error) as error:
                            pending_test = None
                            print(f"Arduino OCR result rejected: {error}")
                            gatewayy.send_ack(arduino, "ERROR", str(error))
            except serial_module.SerialException as error:
                pending_test = None
                print(
                    f"Arduino serial port {SERIAL_PORT} unavailable: {error}. "
                    "Retrying in 5 seconds..."
                )
                _wait_with_camera_preview(
                    camera,
                    preview_frame,
                    gatewayy.RECONNECT_DELAY,
                )
    except KeyboardInterrupt:
        print("\nOCR gateway stopped.")


def main():
    import cv2
    import pytesseract
    import requests
    import serial

    pytesseract.get_tesseract_version()
    rapidocr_engine = None
    try:
        from rapidocr import RapidOCR

        rapidocr_engine = RapidOCR()
    except (ImportError, OSError, RuntimeError) as error:
        print(f"RapidOCR unavailable; using Tesseract fallback: {error}")
    else:
        print("RapidOCR enabled; Tesseract remains available as a fallback")
    preview_setting = os.getenv("CAMERA_PREVIEW")
    if preview_setting is None:
        preview_enabled = bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))
    elif preview_setting.strip().lower() in ("1", "true", "yes", "on"):
        preview_enabled = True
    elif preview_setting.strip().lower() in ("0", "false", "no", "off"):
        preview_enabled = False
    else:
        raise ValueError("CAMERA_PREVIEW must be 1 or 0")

    if preview_enabled and not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        raise RuntimeError("CAMERA_PREVIEW requires a desktop display session")

    camera = open_camera(cv2)
    preview_server = None
    try:
        preview_server = CameraPreviewServer(
            CAMERA_WEB_HOST,
            CAMERA_WEB_PORT,
            region_path=OCR_REGION_PATH,
        )
        preview_server.start()

        def show_camera_frame(frame):
            preview_server.publish_frame(frame, cv2)
            if preview_enabled:
                cv2.imshow("YUTA camera preview", frame)
                cv2.waitKey(1)

        print(
            "YUTA camera preview is available at "
            f"http://<Pi-IP>:{preview_server.address[1]}/ "
            "(phone/tablet must be on the same local network)"
        )
        session = requests.Session()
        queue = gatewayy.TelemetryQueue(gatewayy.QUEUE_DB_PATH)
        run_ocr_gateway(
            serial,
            requests.RequestException,
            session,
            queue,
            camera,
            lambda frame: read_ut501a_frame(
                frame,
                pytesseract,
                preview_server.get_ocr_region(),
                rapidocr_engine,
            ),
            preview_frame=show_camera_frame,
            ocr_status_callback=preview_server.set_ocr_status,
        )
    finally:
        if preview_server is not None:
            preview_server.close()
        if preview_enabled:
            cv2.destroyAllWindows()
        camera.release()


if __name__ == "__main__":
    main()
