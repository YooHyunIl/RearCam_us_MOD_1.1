import os
import sys
import struct
import shutil
import zipfile
import subprocess
import urllib.request
from pathlib import Path

STOCK_APK = "com.syu.us-2126102711.apk"
MOD_APK = "RearCam_us_MOD_1.0_261021_DevNix.apk"
NEW_VERSION_CODE = 2140000000  # 2126102711보다 크고 32비트 최대값(2147483647) 미만

SIGNER_JAR = "uber-apk-signer-1.3.0.jar"
SIGNER_URL = "https://github.com/patrickfav/uber-apk-signer/releases/download/v1.3.0/uber-apk-signer-1.3.0.jar"


def ensure_tool(filename, url):
    if not os.path.exists(filename):
        print(f"[다운로드] {filename} 받는 중...")
        urllib.request.urlretrieve(url, filename)


def get_cert_bytes(apk_path):
    with zipfile.ZipFile(apk_path, "r") as zf:
        for name in zf.namelist():
            if name.startswith("META-INF/") and name.upper().endswith((".RSA", ".EC", ".DSA")):
                return zf.read(name)
    return None


def decode_axml_strings(data):
    sp_offset = 8
    sp_type, sp_hdr_size, sp_size = struct.unpack_from("<HHI", data, sp_offset)
    if sp_type != 0x0001:
        raise ValueError("유효한 Android 바이너리 XML StringPool이 아닙니다.")

    str_count, _, flags, strings_start, _ = struct.unpack_from("<IIIII", data, sp_offset + 8)
    is_utf8 = bool(flags & 0x0100)
    offsets_base = sp_offset + sp_hdr_size
    pool_base = sp_offset + strings_start

    strings = []
    for i in range(str_count):
        rel_off = struct.unpack_from("<I", data, offsets_base + i * 4)[0]
        pos = pool_base + rel_off
        if is_utf8:
            # UTF-16 길이 건너뛰기
            b0 = data[pos]
            pos += 2 if (b0 & 0x80) else 1
            # UTF-8 바이트 길이 읽기
            b0 = data[pos]
            if b0 & 0x80:
                byte_len = ((b0 & 0x7F) << 8) | data[pos + 1]
                pos += 2
            else:
                byte_len = b0
                pos += 1
            strings.append(data[pos : pos + byte_len].decode("utf-8", errors="replace"))
        else:
            u16_len = struct.unpack_from("<H", data, pos)[0]
            pos += 2
            if u16_len & 0x8000:
                u16_len = ((u16_len & 0x7FFF) << 16) | struct.unpack_from("<H", data, pos)[0]
                pos += 2
            strings.append(data[pos : pos + u16_len * 2].decode("utf-16le", errors="replace"))

    return strings, sp_offset + sp_size


def patch_manifest_version_code(manifest_bytes, new_version_code):
    buf = bytearray(manifest_bytes)
    strings, pos = decode_axml_strings(buf)

    if "versionCode" not in strings:
        raise ValueError("AndroidManifest.xml에서 versionCode 속성을 찾을 수 없습니다.")
    vc_idx = strings.index("versionCode")

    patched = False
    while pos + 8 <= len(buf):
        c_type, c_hdr_size, c_size = struct.unpack_from("<HHI", buf, pos)
        if c_size == 0:
            break
        if c_type == 0x0102:  # RES_XML_START_ELEMENT_TYPE
            body = pos + c_hdr_size
            _, name_idx, attr_start, attr_size, attr_count, _, _, _ = struct.unpack_from(
                "<IIHHHHHH", buf, body
            )
            elem_name = strings[name_idx] if 0 <= name_idx < len(strings) else ""
            if elem_name == "manifest":
                for a in range(attr_count):
                    attr_off = body + attr_start + a * attr_size
                    _, attr_name, _, _, _, val_type, old_val = struct.unpack_from(
                        "<IIIHBBI", buf, attr_off
                    )
                    if attr_name == vc_idx and val_type in (0x10, 0x11):
                        struct.pack_into("<I", buf, attr_off + 16, new_version_code)
                        print(f"[패치 완료] versionCode: {old_val} -> {new_version_code}")
                        patched = True
                        break
        if patched:
            break
        pos += c_size

    if not patched:
        raise ValueError("<manifest> 태그 내부의 versionCode 정수값을 수정하지 못했습니다.")
    return bytes(buf)


def main():
    print(f"[현재 폴더 파일 목록] {os.listdir('.')}")
    for f in (STOCK_APK, MOD_APK):
        if not os.path.exists(f):
            print(f"[오류] '{f}' 파일을 찾을 수 없습니다. 파일명을 확인해 주세요.")
            sys.exit(1)

    ensure_tool(SIGNER_JAR, SIGNER_URL)

    stock_cert = get_cert_bytes(STOCK_APK)
    mod_cert = get_cert_bytes(MOD_APK)
    same_signature = (stock_cert is not None) and (stock_cert == mod_cert)

    work_dir = Path("build_work")
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir()

    # 1. 순정 7870 APK에서 64비트(arm64-v8a) 라이브러리 추출
    stock_arm64_libs = {}
    with zipfile.ZipFile(STOCK_APK, "r") as z_stock:
        for item in z_stock.infolist():
            if item.filename.startswith("lib/arm64-v8a/") and item.filename.endswith(".so"):
                stock_arm64_libs[item.filename] = z_stock.read(item.filename)

    # 2. 모드 APK의 AndroidManifest.xml versionCode 직접 패치 및 라이브러리 병합
    unsigned_apk = work_dir / "unsigned.apk"
    existing_files = set()

    with zipfile.ZipFile(MOD_APK, "r") as z_in, zipfile.ZipFile(unsigned_apk, "w") as z_out:
        for item in z_in.infolist():
            name = item.filename
            # 기존 서명 파일 제외 (재서명 준비)
            if name.startswith("META-INF/") and (
                name == "META-INF/MANIFEST.MF"
                or name.upper().endswith((".SF", ".RSA", ".DSA", ".EC"))
            ):
                continue

            raw_data = z_in.read(name)
            if name == "AndroidManifest.xml":
                raw_data = patch_manifest_version_code(raw_data, NEW_VERSION_CODE)

            new_info = zipfile.ZipInfo(name)
            new_info.compress_type = (
                zipfile.ZIP_STORED if name.endswith(".so") else item.compress_type
            )
            z_out.writestr(new_info, raw_data)
            existing_files.add(name)

        # 모드 APK에 없는 7870 전용 arm64-v8a 라이브러리 추가
        for lib_path, lib_bytes in stock_arm64_libs.items():
            if lib_path not in existing_files:
                print(f"[라이브러리 추가] {lib_path}")
                lib_info = zipfile.ZipInfo(lib_path)
                lib_info.compress_type = zipfile.ZIP_STORED
                z_out.writestr(lib_info, lib_bytes)

    # 3. zipalign 및 서명 실행
    signed_dir = work_dir / "signed"
    signed_dir.mkdir()
    cmd = ["java", "-jar", SIGNER_JAR, "-a", str(unsigned_apk), "-o", str(signed_dir)]
    print(f"[실행] {' '.join(cmd)}")
    subprocess.run(cmd, check=True)

    signed_apks = list(signed_dir.glob("*.apk"))
    if not signed_apks:
        print("[오류] 서명된 APK가 생성되지 않았습니다.")
        sys.exit(1)

    out_apk = Path("RearCam_us_MOD_7870_UPDATE.apk")
    shutil.copy2(signed_apks[0], out_apk)

    usb_app_dir = Path("USB_FYT_UPDATE") / "oem" / "app" / "190000000_com.syu.us"
    usb_app_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(signed_apks[0], usb_app_dir / "190000000_com.syu.us.apk")

    print("=" * 60)
    print(f"순정과 서명 키 일치 여부: {same_signature}")
    print("빌드 성공! RearCam_us_MOD_7870_UPDATE.apk 및 USB_FYT_UPDATE 생성 완료")
    print("=" * 60)


if __name__ == "__main__":
    main()
