<div align="center">

<img src="packaging/resources/icon.png" alt="TaskPilot logo" width="112" />

# TaskPilot

### Your calm, careful file workspace

Organize messy folders, find duplicate files, clear out empty items and convert documents.<br />
Every change is previewed first, approved by you, and can be rolled back.

<br />

<a href="https://taskpilot-web-chi.vercel.app"><img src="https://img.shields.io/badge/Open_the_website-taskpilot--web--chi.vercel.app-7770E8?style=for-the-badge&logo=googlechrome&logoColor=white" alt="Open the TaskPilot website" /></a>
&nbsp;
<a href="https://github.com/Sathvik003/TaskPilot-releases/releases/download/v1.0.0/TaskPilot-Setup-1.0.0.exe"><img src="https://img.shields.io/badge/Download_for_Windows-v1.0.0_·_236_MB-191A1D?style=for-the-badge&logo=windows&logoColor=white" alt="Download TaskPilot for Windows" /></a>

<br />

**🌐 Website:** **[https://taskpilot-web-chi.vercel.app](https://taskpilot-web-chi.vercel.app)**
&nbsp;·&nbsp;
**⬇️ Windows app:** **[TaskPilot-Setup-1.0.0.exe](https://github.com/Sathvik003/TaskPilot-releases/releases/download/v1.0.0/TaskPilot-Setup-1.0.0.exe)**

<br />

![React](https://img.shields.io/badge/React_19-20232A?style=flat-square&logo=react&logoColor=61DAFB)
![Vite](https://img.shields.io/badge/Vite-646CFF?style=flat-square&logo=vite&logoColor=white)
![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS_v4-0F172A?style=flat-square&logo=tailwindcss&logoColor=38BDF8)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![Electron](https://img.shields.io/badge/Electron-2B2E3A?style=flat-square&logo=electron&logoColor=9FEAF9)
![PostgreSQL](https://img.shields.io/badge/Neon_Postgres-4169E1?style=flat-square&logo=postgresql&logoColor=white)
![Windows](https://img.shields.io/badge/Windows_10_%7C_11-0078D4?style=flat-square&logo=windows&logoColor=white)

<br />

<img src="docs/images/web-3d-intro.png" alt="TaskPilot 3D welcome tour" width="900" />

</div>

---

## Table of contents

- [The problem](#-the-problem)
- [What TaskPilot does](#-what-taskpilot-does)
- [Website or desktop app?](#-website-or-desktop-app)
- [Website screenshots](#-website)
- [Desktop app screenshots](#-desktop-app-windows)
- [Download and install](#-download-and-install)
- [How it keeps your files safe](#-how-it-keeps-your-files-safe)
- [Tech stack](#-tech-stack)
- [Run it locally](#-run-it-locally)
- [Project structure](#-project-structure)

---

## 🧩 The problem

Most of us have a **Downloads** or **Desktop** folder that slowly turns into a junk drawer:

- 📂 **Clutter.** Hundreds of invoices, photos, installers, screenshots and spreadsheets mixed together, so finding anything takes longer every week.
- 🧬 **Duplicates.** The same photo or PDF saved three times (`IMG_2041 (1).jpg`, `Invoice (1).pdf`…), quietly wasting gigabytes.
- 🕳️ **Empty leftovers.** Zero-byte files and empty "New folder"s that nobody remembers creating.
- ⚠️ **Risky cleanup tools.** Bulk organizers move or delete files the moment you click, with no preview and no way back.
- 🔄 **Untrustworthy converters.** Turning a PDF into Word, or a HEIC into JPG, usually means uploading private documents to a random website.

## ✨ What TaskPilot does

TaskPilot is a file workspace that tidies all of this up **without ever surprising you**.

| | Feature | What it does |
|:-:|---|---|
| 🗂️ | **File Organizer** | Scans a folder and proposes a plan that sorts files into category folders (Images, PDFs, Word documents, spreadsheets, videos, audio, archives, code…). You see every move, tick the ones you approve, and conflicts are skipped, never overwritten. |
| 🧬 | **Duplicate Review** | Finds identical files by **content (SHA-256)**, not by name, suggests which copy to keep and shows how much space you'd reclaim. Redundant copies go to a review folder instead of being deleted. |
| 🕳️ | **Empty Section** | Lists zero-byte files and empty folders (including folders that only hold other empty folders) so you can clear them out in one go. |
| 🔄 | **File Converter** | Converts images (PNG, JPG, WEBP, GIF, BMP, SVG), PDFs, Word, PowerPoint slides, Excel ↔ CSV, and text formats (TXT, Markdown, HTML, JSON, XML). PDF → Word gets an **evidence-based quality grade** and keeps your original untouched. |
| 🕓 | **History & Recovery** | Every organization run is recorded. Quarantined files can be previewed and **restored with one click**. |
| 🎬 | **3D welcome tour** | An interactive, scroll-driven 3D tour of how TaskPilot works, with light and dark themes throughout. |
| 🔐 | **Accounts** | Passwordless sign-in with a one-time email code or **Continue with Google**. |

## 🤔 Website or desktop app?

TaskPilot comes in two flavours that share the same interface and account.

| | 🌐 **Website** | 💻 **Desktop app (Windows)** |
|---|---|---|
| **Get it** | [taskpilot-web-chi.vercel.app](https://taskpilot-web-chi.vercel.app) | [Download the installer](https://github.com/Sathvik003/TaskPilot-releases/releases/download/v1.0.0/TaskPilot-Setup-1.0.0.exe) |
| **Works on** | Any modern browser, including phones | Windows 10 or 11, 64-bit |
| **Your files** | You upload a batch of files or a folder; TaskPilot processes the copies and you **download the result as a ZIP**. Nothing on your computer changes. Uploads are deleted automatically (after 2 hours by default). | Works **directly on folders on your PC**: approved moves happen in place, with full history and rollback. Your files never leave your computer. |
| **Limits** | Up to 100 MB per file and 250 MB per batch | Limited only by your disk |
| **Offline** | Needs an internet connection | Sign in once, then keeps working offline for up to 72 hours |
| **Best for** | Trying TaskPilot instantly, or tidying a batch on any device | Regular cleanups of big folders like Downloads and Desktop |

---

## 🌐 Website

> **Try it now → [https://taskpilot-web-chi.vercel.app](https://taskpilot-web-chi.vercel.app)**

<p align="center">
  <img src="docs/images/web-sign-in.png" alt="TaskPilot sign-in page with the Download for Windows button" width="900" />
  <br /><sub>Sign-in page: passwordless email code or Google, plus the desktop download</sub>
</p>

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/web-dashboard.png" alt="Web dashboard" />
      <br /><sub><b>Dashboard</b>: workspace holder and summary</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/web-file-organizer.png" alt="Web File Organizer with an approved plan" />
      <br /><sub><b>File Organizer</b>: review and approve every move</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/web-duplicate-review.png" alt="Web Duplicate Review" />
      <br /><sub><b>Duplicate Review</b>: SHA-256 verified groups and reclaimable space</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/web-empty-section.png" alt="Web Empty Section" />
      <br /><sub><b>Empty Section</b>: zero-byte files and empty folders</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/web-3d-duplicates.png" alt="3D tour: duplicate detection stage" />
      <br /><sub><b>3D tour</b>: the duplicate-detection stage</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/web-file-organizer-dark.png" alt="Web File Organizer in dark theme" />
      <br /><sub><b>Dark theme</b>: every page, one click away</sub>
    </td>
  </tr>
</table>

<details>
<summary><b>📱 On a phone</b></summary>
<br />
<p align="center">
  <img src="docs/images/web-sign-in-mobile.png" alt="TaskPilot sign-in page on a phone" width="300" />
</p>
</details>

---

## 💻 Desktop app (Windows)

> **Download → [TaskPilot-Setup-1.0.0.exe](https://github.com/Sathvik003/TaskPilot-releases/releases/download/v1.0.0/TaskPilot-Setup-1.0.0.exe)** · Windows 10/11 · 64-bit · 236 MB

<p align="center">
  <img src="docs/images/desktop-file-organizer.png" alt="Desktop File Organizer scanning a Downloads folder" width="900" />
  <br /><sub>File Organizer on the desktop: pick a folder (or a quick folder), scan, approve, execute, and roll back if you change your mind</sub>
</p>

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/desktop-duplicate-review.png" alt="Desktop Duplicate Review" />
      <br /><sub><b>Duplicate Review</b>: redundant copies go to <code>Desktop\Duplicates</code>, originals stay put</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/desktop-file-converter.png" alt="Desktop File Converter" />
      <br /><sub><b>File Converter</b>: local conversion, originals preserved, <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>Space</kbd> radial wheel</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/desktop-empty-section.png" alt="Desktop Empty Section" />
      <br /><sub><b>Empty Section</b>: inspect empty files and folders</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/desktop-file-organizer-dark.png" alt="Desktop File Organizer in dark theme" />
      <br /><sub><b>Dark theme</b> on the desktop</sub>
    </td>
  </tr>
</table>

<sub>Screenshots use a fictional sample folder (<code>C:\Users\Alex\Downloads</code>) and a demo account.</sub>

---

## ⬇️ Download and install

<div align="center">

<a href="https://github.com/Sathvik003/TaskPilot-releases/releases/download/v1.0.0/TaskPilot-Setup-1.0.0.exe"><img src="https://img.shields.io/badge/⬇_Download_TaskPilot_for_Windows-v1.0.0-7770E8?style=for-the-badge&logo=windows&logoColor=white" alt="Download TaskPilot for Windows" height="44" /></a>

</div>

| | |
|---|---|
| **File** | `TaskPilot-Setup-1.0.0.exe` |
| **Version** | 1.0.0 |
| **Requires** | Windows 10 or 11, 64-bit (x64) |
| **Size** | 236 MB (236,024,938 bytes) |
| **SHA-256** | `f885fb184b23b290525bde80f1509e3db265a2bd8378d7af97229a4942791fae` |
| **All releases** | [github.com/Sathvik003/TaskPilot-releases](https://github.com/Sathvik003/TaskPilot-releases/releases) |

1. Download and run **TaskPilot-Setup-1.0.0.exe**.
2. The installer is **not code-signed yet**, so Windows SmartScreen may show *"Windows protected your PC"*. Choose **More info → Run anyway**.
3. Choose where to install, then launch **TaskPilot** from the Start menu and sign in with your TaskPilot account.

<details>
<summary><b>Verify the download (optional)</b></summary>

In PowerShell, in your Downloads folder:

```powershell
Get-FileHash .\TaskPilot-Setup-1.0.0.exe -Algorithm SHA256
```

The hash must be `F885FB184B23B290525BDE80F1509E3DB265A2BD8378D7AF97229A4942791FAE`.
</details>

Your history, conversion records and backups are kept in `%LOCALAPPDATA%\TaskPilot\data`, outside the install folder, so updating or uninstalling never touches them.

---

## 🛡️ How it keeps your files safe

- **Preview first, act second.** Nothing moves until you approve it, item by item or all at once.
- **No silent overwrites.** Name clashes are flagged as conflicts and skipped.
- **Undo is built in.** Every desktop run is journaled. Files are quarantined rather than deleted, and can be restored from *Quarantine / Recovery*.
- **Protected locations.** System folders and drive roots are refused; executables are revealed in File Explorer, never launched.
- **Originals are never modified** by the converter, and existing files are never overwritten.
- **Private by design.** The desktop app keeps your files on your PC. The website only sees the copies you upload, deletes them automatically, and only your signed-in session can download the results.
- **Secure accounts.** Passwordless sign-in (one-time email codes, Google OAuth), rate limiting, and signed short-lived tokens for the desktop app.

---

## 🧰 Tech stack

| Layer | Technology |
|---|---|
| **Frontend** | React 19 · Vite · Tailwind CSS v4 · lucide icons · CSS 3D and custom motion toolkit · `docx-preview` |
| **Backend** | Python · FastAPI · Pydantic · PyJWT (Ed25519) · Google OAuth (OIDC) |
| **File engines** | PyMuPDF · pdf2docx · python-docx · python-pptx · openpyxl · Pillow · optional LibreOffice and Tesseract OCR |
| **Data** | Neon Postgres (website) · SQLite (desktop, on your PC) |
| **Desktop** | Electron · PyInstaller-bundled backend · NSIS installer (electron-builder) |
| **Hosting** | Vercel (website) · Render (API) · GitHub Releases (installer) · Brevo (sign-in emails) |
| **Quality** | Vitest + Testing Library · Python `unittest` suites · oxlint |

---

## 🚀 Run it locally

**Requirements:** Node.js 22 and Python 3.14 (the versions TaskPilot is developed with), and Windows for the desktop build.

```bash
# 1. Backend
cd backend
python -m venv venv
venv\Scripts\activate            # macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
copy .env.example .env           # then fill in your own values (never commit .env)
uvicorn main:app --reload --port 8000

# 2. Frontend (in a second terminal)
cd frontend
npm install
npm run dev                      # http://localhost:5173

# 3. Desktop app in development (optional, from frontend/)
npm run desktop:dev
```

**Tests and checks**

```bash
cd frontend && npm test && npm run lint && npm run build
cd backend && venv\Scripts\python -m unittest test_file_organizer   # each test_*.py suite runs on its own
```

**Build the Windows installer:** `npm run desktop:package` (from `frontend/`). See [packaging/README.md](packaging/README.md) for details.

---

## 🗂️ Project structure

```
taskpilot/
├── backend/          FastAPI API: auth, organizer, converter, cloud (web) jobs
│   ├── auth/         email codes, Google sign-in, sessions, desktop tokens
│   ├── organizer/    scanning, plans, execution, rollback
│   ├── conversion/   converters and PDF → Word quality checks
│   └── cloud/        web uploads, analysis and ZIP exports
├── frontend/         React app (website + desktop interface)
│   ├── src/          pages, components, 3D tour, services
│   └── electron/     desktop shell, secure preload, backend supervisor
├── packaging/        Windows installer build (electron-builder + PyInstaller)
├── docs/images/      README screenshots
└── render.yaml       API deployment (Render)
```

---

<div align="center">

**Ready to tidy up?**

<a href="https://taskpilot-web-chi.vercel.app"><img src="https://img.shields.io/badge/Open_TaskPilot_in_your_browser-7770E8?style=for-the-badge&logo=googlechrome&logoColor=white" alt="Open TaskPilot" /></a>
&nbsp;
<a href="https://github.com/Sathvik003/TaskPilot-releases/releases/download/v1.0.0/TaskPilot-Setup-1.0.0.exe"><img src="https://img.shields.io/badge/Download_for_Windows-191A1D?style=for-the-badge&logo=windows&logoColor=white" alt="Download for Windows" /></a>

<sub>Made with care for calm, clutter-free folders.</sub>

</div>
