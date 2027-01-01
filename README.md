# Scrollx YouTube Auto Uploader (100% Free)

Google Sheets (`Scrollx_10_Videos_Schedule` -> `Schedule` tab) ലെ `Status = Ready` ആയ ആദ്യത്തെ വരി വായിച്ച്, Google Drive (`scrollx` ഫോൾഡർ) ൽ നിന്ന് `.mp4` ഡൗൺലോഡ് ചെയ്ത്, YouTube Data API v3 വഴി ഓട്ടോമാറ്റിക് ആയി അപ്‌ലോഡ് ചെയ്യുകയും, ശേഷം ഷീറ്റിലെ `Status`, `YouTube_Status` എന്നിവ `Posted` ആക്കി അപ്‌ഡേറ്റ് ചെയ്യുകയും ചെയ്യുന്ന Python + GitHub Actions പ്രോജക്റ്റ്.

## Features
- **100% Free**: GitHub Actions (`ubuntu-latest`) + Google Drive/Sheets/YouTube Data API free tier.
- **Auto Schedule**: ദിവസവും **6:00 AM IST (`30 0 * * *` UTC)**, **1:30 PM IST (`0 8 * * *` UTC)**, **5:30 PM IST (`0 12 * * *` UTC)**, **8:30 PM IST (`0 15 * * *` UTC)** എന്നീ സമയങ്ങളിൽ തനിയെ റൺ ആകും (`Schedule_ISO` സമയം ആകുമ്പോൾ മാത്രം അപ്‌ലോഡ് ചെയ്യും).
- **Safe Manual Test (`DRY_RUN`)**: GitHub Actions-ൽ `Run workflow` -> `dry_run: true` ഉപയോഗിച്ച് അപ്‌ലോഡ് ചെയ്യാതെ ടെസ്റ്റ് ചെയ്യാം.
- **Optional Facebook Page Graph API**: `FB_PAGE_ID`, `FB_PAGE_ACCESS_TOKEN` എന്നിവ GitHub Secrets-ൽ ചേർത്താൽ Facebook Page-ലേക്കും ഒപ്പം വീഡിയോ അപ്‌ലോഡ് ആകും.

## Files
- `auto_upload.py` — പ്രധാന ഓട്ടോ-അപ്‌ലോഡ് സ്ക്രിപ്റ്റ്.
- `get_refresh_token.py` — Google Cloud Console-ൽ നിന്ന് `GOOGLE_REFRESH_TOKEN` ഒറ്റത്തവണ എടുക്കാനുള്ള ഹെൽപ്പർ.
- `get_fb_page_token.py` — Meta Graph API വഴി expire ആകാത്ത `FB_PAGE_ID`, `FB_PAGE_ACCESS_TOKEN` എന്നിവ എടുക്കാനുള്ള ഹെൽപ്പർ.
- `.github/workflows/auto_upload.yml` — ദിവസേന റൺ ആകുന്ന GitHub Actions workflow.
- `requirements.txt` — Python പാക്കേജുകൾ.
- `.env.example` — ലോക്കൽ ടെസ്റ്റിംഗിനുള്ള എൻവയോൺമെന്റ് വേരിയബിളുകൾ.
- `tests/test_auto_upload.py` — യൂണിറ്റ് ടെസ്റ്റുകൾ.
