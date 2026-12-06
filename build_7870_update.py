import os
import re
import sys
import shutil
import zipfile
import subprocess
import urllib.request
from pathlib import Path

STOCK_APK = "com.syu.us-2126102711.apk"
MOD_APK = "RearCam_us_MOD_1.0_261021_DevNix.apk"
NEW_VERSION_CODE = "2140000000"  # 2126102711보다 크고 32비트 최대값(2147483647) 미만
NEW_VERSION_NAME = "1.0_261027_7870_MOD"

APKTOOL_JAR = "apktool_2.10.0.jar"
APKTOOL_URL = "https://github.com/iBotPeaches/Apktool/releases/download/v2.10.0/apktool_2.10.0.jar"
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


def run_cmd(cmd):
    print(f"[실행] {' '.join(cmd)}")
    subprocess.run(cmd, check=True)


def main():
    for f in (STOCK_APK, MOD_APK):
        if not os.path.exists(f):
            print(f"[오류] 현재 폴더에 '{f}' 파일이 없습니다.")
            sys.exit(1)

    ensure_tool(APKTOOL_JAR, APKTOOL_URL)
    ensure_tool(SIGNER_JAR, SIGNER_URL)

    # 1. 서명 인증서 비교 (직접 APK 업데이트 가능 여부 확인)
    stock_cert = get_cert_bytes(STOCK_APK)
    mod_cert = get_cert_bytes(MOD_APK)
    same_signature = (stock_cert is not None) and (stock_cert == mod_cert)

    work_dir = Path("build_work")
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir()

    stock_dir = work_dir / "stock"
    mod_dir = work_dir / "mod"

    # 2. 두 APK 디컴파일
    run_cmd(["java", "-jar", APKTOOL_JAR, "d", "-f", STOCK_APK, "-o", str(stock_dir)])
    run_cmd(["java", "-jar", APKTOOL_JAR, "d", "-f", MOD_APK, "-o", str(mod_dir)])

    # 3. 64비트(arm64-v8a) 네이티브 라이브러리 호환성 보강
    stock_arm64 = stock_dir / "lib" / "arm64-v8a"
    mod_arm64 = mod_dir / "lib" / "arm64-v8a"
    if stock_arm64.exists():
        mod_arm64.mkdir(parents=True, exist_ok=True)
        for so_file in stock_arm64.glob("*.so"):
            target_so = mod_arm64 / so_file.name
            if not target_so.exists():
                print(f"[라이브러리 추가] 7870 전용 64비트 모듈 복사: {so_file.name}")
                shutil.copy2(so_file, target_so)

    # 4. apktool.yml 내 versionCode 및 versionName 상향 패치
    yml_path = mod_dir / "apktool.yml"
    yml_text = yml_path.read_text(encoding="utf-8")
    yml_text = re.sub(
        r"versionCode:\s*['\"]?\d+['\"]?",
        f"versionCode: '{NEW_VERSION_CODE}'",
        yml_text,
    )
    yml_text = re.sub(
        r"versionName:\s*['\"].*?['\"]",
        f"versionName: '{NEW_VERSION_NAME}'",
        yml_text,
    )
    yml_path.write_text(yml_text, encoding="utf-8")
    print(f"[버전 패치 완료] versionCode={NEW_VERSION_CODE}, versionName={NEW_VERSION_NAME}")

    # 5. 재빌드 및 서명
    unsigned_apk = work_dir / "unsigned.apk"
    signed_dir = work_dir / "signed"
    signed_dir.mkdir()

    run_cmd(["java", "-jar", APKTOOL_JAR, "b", str(mod_dir), "-o", str(unsigned_apk)])
    run_cmd(["java", "-jar", SIGNER_JAR, "-a", str(unsigned_apk), "-o", str(signed_dir)])

    signed_apks = list(signed_dir.glob("*.apk"))
    if not signed_apks:
        print("[오류] 서명된 APK 생성에 실패했습니다.")
        sys.exit(1)

    # 6. 업데이트용 결과물 2종 출력
    out_apk = Path("RearCam_us_MOD_7870_UPDATE.apk")
    shutil.copy2(signed_apks[0], out_apk)

    usb_app_dir = Path("USB_FYT_UPDATE") / "oem" / "app" / "190000000_com.syu.us"
    usb_app_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(signed_apks[0], usb_app_dir / "190000000_com.syu.us.apk")

    print("\n" + "=" * 60)
    print("빌드가 완료되었습니다!")
    print(f"1) 일반 업데이트용 APK : {out_apk.resolve()}")
    print(f"2) USB 펌웨어 업데이트용: {Path('USB_FYT_UPDATE').resolve()}")
    if same_signature:
        print("[안내] 순정과 서명 키가 일치합니다. 헤드유닛에서 1번 APK를 실행해 바로 '업데이트'하세요.")
    else:
        print("[안내] 순정(WDFL)과 서명 키가 다릅니다. 1번 APK 설치 시 '패키지 충돌'이 발생하면 2번 USB 업데이트 방식을 사용하세요.")
    print("=" * 60)


if __name__ == "__main__":
    main()