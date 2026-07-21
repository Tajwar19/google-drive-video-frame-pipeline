# Google Drive Video Frame Pipeline

Download videos listed in a Google Sheet, then extract one JPEG frame per
second. Videos and frames are named and organized using the Staff ID and Staff
Name stored in the sheet.

No paid API key is required. The downloader uses Google OAuth 2.0 and the free
Google Workspace API quota.

## What this project does

1. Reads rows from a Google Sheet.
2. Extracts the Google Drive file ID from each video link.
3. Downloads every accessible video.
4. Creates a CSV download report.
5. Extracts a frame at 0s, 1s, 2s, 3s, and so on.
6. Saves frames inside a directory named after the Staff ID.
7. Creates a CSV frame-extraction report.

## Requirements

- Windows 10 or Windows 11
- Python 3.10 or newer
- A Google account that can open the Sheet and all linked Drive videos
- A free Google Cloud project

Check Python before continuing:

```powershell
python --version
```

If the command is not recognized, install Python from
[python.org](https://www.python.org/downloads/) and enable **Add Python to
PATH** during installation.

## Quick start

Open PowerShell in the project directory:

```powershell
cd D:\HTP
```

Install every dependency with one command:

```powershell
python -m pip install -r requirements.txt
```

After completing the Google setup and `.env` configuration below, test two
downloads:

```powershell
python download_drive_videos_from_sheet.py --limit 2
```

Download all videos:

```powershell
python download_drive_videos_from_sheet.py
```

Extract one frame per second:

```powershell
python extract_video_frames.py
```

## Google Cloud setup

This setup is required only once.

### 1. Create a project and enable APIs

1. Open [Google Cloud Console](https://console.cloud.google.com/).
2. Create a project or select an existing project.
3. Open **APIs & Services > Library**.
4. Search for **Google Sheets API** and click **Enable**.
5. Search for **Google Drive API** and click **Enable**.

Billing is not required for this workflow.

### 2. Configure the OAuth audience

1. Open **Google Auth Platform > Branding** and enter an app name and support
   email.
2. Open **Google Auth Platform > Audience**.
3. Select **External** and keep the publishing status as **Testing**.
4. Under **Test users**, add the Google account that will run the downloader.

Using **Internal** with a personal Gmail account causes `Error 403:
org_internal`.

### 3. Create the Desktop OAuth client

1. Open **Google Auth Platform > Clients**.
2. Click **Create client**.
3. Select **Desktop app**.
4. Create the client and download its JSON file.
5. Rename the downloaded file to `credentials.json`.
6. Place it in this project directory, next to the Python scripts.

Expected location:

```text
D:\HTP\credentials.json
```

Do not share or upload this file.

## Configure `.env`

Create a file named `.env` in the project directory:

```text
D:\HTP\.env
```

Add these three lines:

```dotenv
GOOGLE_SPREADSHEET_URL=https://docs.google.com/spreadsheets/d/YOUR_SPREADSHEET_ID/edit
GOOGLE_CREDENTIALS_FILE=credentials.json
GOOGLE_TOKEN_FILE=token.json
```

Replace `YOUR_SPREADSHEET_ID` with the ID from the Google Sheet URL. You may
also paste the complete Sheet URL as the value.

Example URL structure:

```text
https://docs.google.com/spreadsheets/d/SPREADSHEET_ID/edit
```

The scripts load `.env` from the project directory, so they work even when
started from another directory.

## Required Google Sheet columns

The first row must contain headers. These names work without code changes:

| Column | Expected header | Example |
|---|---|---|
| Submission time | `Timestamp` | `07/15/2026 20:32:33` |
| Staff identifier | `Staff ID` | `539550` |
| Staff name | `Name` | `Ripon Kumar Paul` |
| Google Drive link | `Video uploader` | `https://drive.google.com/open?id=...` |

The default sheet tab is `Form Responses 1`. If the tab has a different name,
run:

```powershell
python download_drive_videos_from_sheet.py --range "'Sheet1'!A:ZZ"
```

## Download videos

Always test a small number of rows first:

```powershell
python download_drive_videos_from_sheet.py --limit 2
```

The first run opens a browser. Sign in with the Google account that can access
the Sheet and videos, then approve the requested read-only permissions. A local
`token.json` file is created so later runs normally do not require another
login.

After the test succeeds, download every row:

```powershell
python download_drive_videos_from_sheet.py
```

Default output directory:

```text
C:\Users\<your-user>\Downloads\Downloaded_Videos
```

Downloaded filename format:

```text
StaffID_StaffName_YYYY-MM-DD_HH-MM-SS_Last8DriveID.extension
```

Example:

```text
539550_Ripon_Kumar_Paul_2026-07-15_20-32-33_1qQe2n44.mp4
```

Files that already exist with the correct Drive file size are skipped. Failed
rows do not stop later downloads.

Download report:

```text
D:\HTP\download_report.csv
```

## Extract frames

Run the frame extractor after the videos are downloaded:

```powershell
python extract_video_frames.py
```

By default, it reads from:

```text
C:\Users\<your-user>\Downloads\Downloaded_Videos
```

Frames are saved by Staff ID:

```text
C:\Users\<your-user>\Downloads\Extracted_Frames\539550
```

Example frame filenames:

```text
539550_a1b2c3d4_t0000000000ms.jpg
539550_a1b2c3d4_t0000001000ms.jpg
539550_a1b2c3d4_t0000002000ms.jpg
```

The eight-character video key prevents frames from different videos belonging
to the same Staff ID from overwriting each other.

Existing frames are skipped. To deliberately regenerate every frame:

```powershell
python extract_video_frames.py --overwrite
```

Frame extraction report:

```text
D:\HTP\frame_extraction_report.csv
```

## Useful options

### Downloader

```powershell
# Process only two sheet rows
python download_drive_videos_from_sheet.py --limit 2

# Use another download directory
python download_drive_videos_from_sheet.py --output "D:\Downloaded_Videos"

# Show diagnostic logs
python download_drive_videos_from_sheet.py --verbose

# Display every option
python download_drive_videos_from_sheet.py --help
```

### Frame extractor

```powershell
# Extract one frame every two seconds
python extract_video_frames.py --interval 2

# Use custom input and output directories
python extract_video_frames.py --input "D:\Videos" --output "D:\Frames"

# Regenerate existing frames
python extract_video_frames.py --overwrite

# Display every option
python extract_video_frames.py --help
```

## Rerunning the pipeline

Both scripts are safe to rerun:

- Correctly downloaded videos are skipped.
- Existing frames are skipped unless `--overwrite` is used.
- CSV reports are replaced atomically after a successful run.
- Incomplete `.part` files are cleaned up automatically.

## Troubleshooting

### `python` is not recognized

Install Python and enable **Add Python to PATH**, then restart VS Code or
PowerShell.

### `ModuleNotFoundError`

Install all dependencies:

```powershell
python -m pip install -r requirements.txt
```

### `Error 403: org_internal`

Set the OAuth audience to **External**, keep the app in **Testing**, and add the
login account under **Test users**.

### `credentials.json` not found

Confirm that the file exists in the path configured by
`GOOGLE_CREDENTIALS_FILE` in `.env`.

### OAuth login stopped working

Delete `token.json`, run the downloader again, and complete the browser login.

### Sheet or Drive access denied

Use the same Google account that can manually open the Sheet and every linked
video. The file owner may also disable downloads.

### Video column not found

Rename the link column to `Video uploader` or use one of the supported headers:
`Video upload`, `Video`, `Video link`, or `Drive link`.

### Frames show fewer folders than videos

This is normal when one Staff ID has multiple videos. Those videos share the
same Staff ID directory but use different video keys in their frame filenames.

## Project files

```text
download_drive_videos_from_sheet.py   Download videos from Sheet/Drive
extract_video_frames.py               Extract frames from downloaded videos
requirements.txt                      Install all dependencies
requirements_google_drive_downloader.txt
requirements_frame_extractor.txt
test_downloader_helpers.py
test_frame_extractor.py
.env                                  Local configuration; never commit
credentials.json                      OAuth client; never commit
token.json                            Generated login token; never commit
```

## Run tests

```powershell
python -m unittest discover -v
```

## Security before publishing

Never commit or upload these files:

```text
.env
credentials.json
token.json
client_secret_*.json
```

They are already excluded by `.gitignore`. Before pushing, review the staged
files with:

```powershell
git status
git diff --cached
```
