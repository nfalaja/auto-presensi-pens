# -*- coding: utf-8 -*-
"""
ETHOL PENS Client
Otentikasi CAS SSO, Fast API monitoring, dan eksekusi presensi langsung via HTTP requests (tanpa browser).
"""

import os
import re
import time
import datetime
import requests

from core.config import (
    BASE_URL, PENS_PASSWORD, PENS_NETID,
    load_matkul_list, LOG_FILE
)

CAS_LOGIN_URL = "https://login.pens.ac.id/cas/login?service=https%3A%2F%2Fethol.pens.ac.id%2Fapi%2Fauth%2Fcas-callback"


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

    def refresh_session(self):
        """Login langsung ke CAS SSO PENS via HTTP requests (< 2 detik, tanpa browser)."""
        log("Memperbarui sesi login CAS PENS via HTTP...")
        s = requests.Session()
        try:
            r = s.get(CAS_LOGIN_URL, timeout=15)
            lt = re.search(r'name="lt"\s+value="([^"]+)"', r.text)
            ex = re.search(r'name="execution"\s+value="([^"]+)"', r.text)
            ev = re.search(r'name="_eventId"\s+value="([^"]+)"', r.text)

            payload = {
                "username": PENS_NETID,
                "password": PENS_PASSWORD,
                "lt": lt.group(1) if lt else "",
                "_eventId": ev.group(1) if ev else "submit",
                "submit": "LOGIN"
            }
            if ex:
                payload["execution"] = ex.group(1)

            s.post(r.url, data=payload, allow_redirects=True, timeout=15)

            cookies = s.cookies.get_dict()
            if "token" not in cookies:
                log("Login CAS gagal: cookie token tidak ditemukan.")
                return None

            self.cached_cookies = cookies
            self.last_login_time = time.time()

            r_tok = s.get(f"{BASE_URL}/api/auth/validasi-token", timeout=10)
            if r_tok.status_code == 200:
                self.mahasiswa_nomor = r_tok.json().get("nomor")
                log(f"Login CAS berhasil! Mahasiswa nomor: {self.mahasiswa_nomor}")
            else:
                log("Login CAS berhasil, namun gagal validasi token.")

            return self.cached_cookies
        except Exception as e:
            log(f"Login CAS gagal: {e}")
            return None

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
        """Memeriksa semua matkul via Fast API (~0.5 detik). Return list matkul yang terbuka."""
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
        """Melakukan presensi langsung via API POST /api/presensi/mahasiswa."""
        log(f"Mengeksekusi presensi via API untuk: {nama_matkul}...")
        if not self._ensure_session() or not self.mahasiswa_nomor:
            log("Gagal mendapatkan sesi atau nomor mahasiswa.")
            return False

        session = self._get_session()
        kuliah_id = int(url_matkul.rstrip("/").split("/")[-1])

        try:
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

            payload = {
                "kuliah": kuliah_id,
                "jenis_schema": jenis_schema,
                "mahasiswa": self.mahasiswa_nomor,
                "key": key,
                "kuliah_asal": kuliah_asal
            }
            r_post = session.post(f"{BASE_URL}/api/presensi/mahasiswa", json=payload, timeout=15)
            log(f"Response ({r_post.status_code}): {r_post.text}")

            if r_post.status_code == 200:
                res_json = r_post.json()
                if res_json.get("sukses"):
                    log(f"Presensi BERHASIL via API untuk: {nama_matkul}! ({res_json.get('pesan', '')})")
                    return True
                pesan = str(res_json.get("pesan", ""))
                log(f"Presensi ditolak API untuk {nama_matkul}: {pesan}")
                if "sudah" in pesan.lower():
                    return True
                return False

            return False
        except Exception as e:
            log(f"Error execute_attendance API: {e}")
            return False
