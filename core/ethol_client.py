# -*- coding: utf-8 -*-
"""
ETHOL PENS Client
Mengurus otentikasi CAS SSO, Fast API monitoring, dan eksekusi presensi langsung via API.
"""

import os
import time
import datetime
import requests
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import NoSuchElementException
from webdriver_manager.chrome import ChromeDriverManager

from core.config import (
    BASE_URL, LOGIN_URL, PENS_PASSWORD, PENS_NETID,
    OPERA_GX_PATH, load_matkul_list, LOG_FILE
)


def log(msg):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


class EtholClient:
    def __init__(self):
        self.cached_cookies = {}
        self.mahasiswa_nomor = None
        self.last_login_time = 0

    def _get_session(self):
        s = requests.Session()
        for k, v in self.cached_cookies.items():
            s.cookies.set(k, v)
        return s

    def make_driver(self):
        options = Options()
        if os.name == 'nt' and os.path.exists(OPERA_GX_PATH):
            options.binary_location = OPERA_GX_PATH

        options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--window-size=1280,900")
        options.add_argument("--log-level=3")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-logging", "enable-automation"])

        try:
            if os.name == 'nt':
                service = Service(ChromeDriverManager(driver_version="155.0.8059.85").install())
            else:
                service = Service(ChromeDriverManager().install())
        except Exception:
            service = Service()

        driver = webdriver.Chrome(service=service, options=options)
        driver.implicitly_wait(5)
        return driver

    def refresh_session(self):
        """Melakukan login ke CAS SSO PENS dan memperbarui cookie session + nomor mahasiswa"""
        log("Memperbarui sesi login CAS PENS...")
        driver = self.make_driver()
        try:
            driver.get(LOGIN_URL)

            # 1. Klik Masuk/Login di landing
            try:
                masuk_btn = WebDriverWait(driver, 10).until(EC.element_to_be_clickable(
                    (By.XPATH, '//a[contains(text(),"Masuk") or contains(text(),"Login")]'
                               '| //button[contains(text(),"Masuk") or contains(text(),"Login")]')
                ))
                masuk_btn.click()
                time.sleep(2)
            except Exception:
                pass

            # 2. Opsi SSO Mahasiswa
            try:
                sso_btn = WebDriverWait(driver, 10).until(EC.element_to_be_clickable(
                    (By.XPATH, '//*[contains(text(),"Dosen / Staff / Mahasiswa") or contains(text(),"SSO PENS")]'
                               '/ancestor-or-self::a | //*[contains(text(),"Dosen / Staff / Mahasiswa")]'
                               '/ancestor-or-self::button')
                ))
                sso_btn.click()
                time.sleep(3)
            except Exception:
                pass

            # 3. Form CAS
            netid_field = WebDriverWait(driver, 20).until(EC.presence_of_element_located(
                (By.CSS_SELECTOR, 'input[name="username"], input[id="username"], '
                                  'input[name="netid"], input[id="netid"], '
                                  'input[type="text"]:not([name="lt"])')
            ))
            netid_field.clear()
            netid_field.send_keys(PENS_NETID)

            pass_field = driver.find_element(By.CSS_SELECTOR, 'input[name="password"], input[type="password"]')
            pass_field.clear()
            pass_field.send_keys(PENS_PASSWORD)

            try:
                submit_btn = driver.find_element(By.CSS_SELECTOR, 'input[type="submit"], button[type="submit"]')
            except NoSuchElementException:
                submit_btn = driver.find_element(By.XPATH, '//button | //input[@value="LOGIN"]')
            submit_btn.click()

            WebDriverWait(driver, 30).until(EC.url_contains("/mahasiswa"))
            log("Login CAS berhasil!")

            cookies = driver.get_cookies()
            self.cached_cookies = {c['name']: c['value'] for c in cookies}
            self.last_login_time = time.time()

            # Ambil nomor mahasiswa dari validasi-token
            try:
                r = self._get_session().get(f"{BASE_URL}/api/auth/validasi-token", timeout=10)
                if r.status_code == 200:
                    self.mahasiswa_nomor = r.json().get("nomor")
                    log(f"Mahasiswa nomor: {self.mahasiswa_nomor}")
            except Exception as e:
                log(f"Gagal ambil validasi-token: {e}")

            return self.cached_cookies
        except Exception as e:
            log(f"Login gagal: {e}")
            return None
        finally:
            driver.quit()

    def _ensure_session(self):
        # JWT token ETHOL berlaku 15 menit (900 detik); refresh tiap 12 menit agar tidak expired
        if not self.cached_cookies or 'token' not in self.cached_cookies or (time.time() - self.last_login_time) > 720:
            return bool(self.refresh_session())
        if not self.mahasiswa_nomor:
            try:
                r = self._get_session().get(f"{BASE_URL}/api/auth/validasi-token", timeout=10)
                if r.status_code == 200:
                    self.mahasiswa_nomor = r.json().get("nomor")
            except Exception:
                pass
        return True

    def check_active_attendance(self):
        """Memeriksa semua matkul via Fast API (0.5 detik). Return list matkul yang terbuka."""
        if not self._ensure_session():
            return []

        matkul_list = load_matkul_list()
        if not matkul_list:
            return []

        session = self._get_session()
        opened_courses = []

        for item in matkul_list:
            url = item["url"]
            title = item["title"]
            kuliah_id = url.rstrip("/").split("/")[-1]

            api_url = f"{BASE_URL}/api/presensi/aktif-kuliah?kuliah={kuliah_id}&jenis_schema=4"
            try:
                r = session.get(api_url, timeout=5)
                if r.status_code in [401, 403]:
                    self.refresh_session()
                    return []

                data = r.json()
                if isinstance(data, list) and len(data) > 0:
                    sesi = data[0]
                    session_key = sesi.get("key", str(kuliah_id))
                    opened_courses.append({
                        "id": kuliah_id,
                        "session_id": session_key,
                        "key": session_key,
                        "jenis_schema": sesi.get("jenisSchema", 4),
                        "title": title,
                        "url": url,
                        "raw_data": sesi
                    })
            except Exception:
                pass

        return opened_courses

    def execute_attendance(self, url_matkul, nama_matkul):
        """Melakukan presensi langsung via API POST /api/presensi/mahasiswa (tanpa browser)."""
        log(f"Mengeksekusi presensi via API untuk: {nama_matkul}...")
        if not self._ensure_session() or not self.mahasiswa_nomor:
            log("Gagal mendapatkan sesi atau nomor mahasiswa.")
            return False

        session = self._get_session()
        kuliah_id = int(url_matkul.rstrip("/").split("/")[-1])

        try:
            # 1. Ambil key sesi presensi aktif
            r_aktif = session.get(
                f"{BASE_URL}/api/presensi/aktif-kuliah",
                params={"kuliah": kuliah_id, "jenis_schema": 4},
                timeout=10
            )
            if r_aktif.status_code in [401, 403]:
                if not self.refresh_session():
                    return False
                session = self._get_session()
                r_aktif = session.get(
                    f"{BASE_URL}/api/presensi/aktif-kuliah",
                    params={"kuliah": kuliah_id, "jenis_schema": 4},
                    timeout=10
                )

            aktif_list = r_aktif.json()
            if not isinstance(aktif_list, list) or len(aktif_list) == 0:
                log(f"Sesi presensi {nama_matkul} sudah tidak aktif / ditutup.")
                return False

            sesi = aktif_list[0]
            key = sesi.get("key")
            jenis_schema = sesi.get("jenisSchema", 4)

            # 2. Ambil kuliah_asal
            kuliah_asal = kuliah_id
            try:
                r_mk = session.get(
                    f"{BASE_URL}/api/kuliah/by-kuliah-js",
                    params={"kuliah": kuliah_id, "jenisSchema": jenis_schema},
                    timeout=10
                )
                mk_data = r_mk.json()
                if isinstance(mk_data, list) and len(mk_data) > 0:
                    kuliah_asal = mk_data[0].get("kuliah_asal", kuliah_id)
            except Exception:
                pass

            # 3. Kirim POST presensi mahasiswa
            payload = {
                "kuliah": kuliah_id,
                "jenis_schema": jenis_schema,
                "mahasiswa": self.mahasiswa_nomor,
                "key": key,
                "kuliah_asal": kuliah_asal
            }
            log(f"POST /api/presensi/mahasiswa payload: {payload}")
            r_post = session.post(f"{BASE_URL}/api/presensi/mahasiswa", json=payload, timeout=15)
            log(f"Response ({r_post.status_code}): {r_post.text}")

            if r_post.status_code == 200:
                res_json = r_post.json()
                if res_json.get("sukses"):
                    log(f"Presensi BERHASIL via API untuk: {nama_matkul}! ({res_json.get('pesan', '')})")
                    return True
                else:
                    pesan = str(res_json.get("pesan", ""))
                    log(f"Presensi ditolak API untuk {nama_matkul}: {pesan}")
                    if "sudah" in pesan.lower():
                        return True
                    return False

            return False
        except Exception as e:
            log(f"Error execute_attendance API: {e}")
            return False
