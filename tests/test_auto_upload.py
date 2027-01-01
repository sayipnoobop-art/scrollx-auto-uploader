"""Unit tests for auto_upload.py (fully mocked, no external network calls)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import auto_upload  # noqa: E402
import get_fb_page_token  # noqa: E402


SAMPLE_HEADERS = [
    "Video_ID",
    "Topic_Name",
    "Schedule_Date",
    "Schedule_Time_IST",
    "Schedule_ISO",
    "Drive_File_Name",
    "Drive_File_URL",
    "YouTube_Title",
    "Caption_Under_100_Words",
    "Hashtags_Lowercase",
    "YouTube_Description",
    "FB_IG_Caption_Full",
    "Status",
    "YouTube_Status",
    "Instagram_Status",
    "Facebook_Status",
]


def _make_config(**overrides) -> auto_upload.UploadConfig:
    defaults = dict(
        client_id="cid",
        client_secret="csecret",
        refresh_token="rtoken",
        spreadsheet_id="sheet123",
        sheet_name="Schedule",
        drive_folder_id="folder123",
        youtube_privacy_status="public",
        youtube_category_id="27",
        youtube_default_language="ml",
        fb_page_id="",
        fb_page_access_token="",
        fb_graph_api_version="v21.0",
        fb_fail_workflow=False,
        dry_run=False,
    )
    defaults.update(overrides)
    return auto_upload.UploadConfig(**defaults)


def _make_row(
    video_id: str,
    drive_file: str,
    title: str,
    status: str,
    yt_status: str = "Pending",
    fb_status: str = "Pending",
    schedule_iso: str = "2026-12-30T20:30:00+05:30",
) -> list[str]:
    return [
        video_id,
        f"Topic {video_id}",
        "2026-12-30",
        "20:30",
        schedule_iso,
        drive_file,
        f"https://drive.google.com/file/d/id_{video_id}/view",
        title,
        "Short caption",
        "#kerala #malayalamshorts #scrollx",
        "Full YouTube description",
        "Full Facebook caption",
        status,
        yt_status,
        "Pending",
        fb_status,
    ]


class HelperTests(unittest.TestCase):
    def test_col_index_to_a1(self) -> None:
        self.assertEqual(auto_upload.col_index_to_a1(0), "A")
        self.assertEqual(auto_upload.col_index_to_a1(12), "M")
        self.assertEqual(auto_upload.col_index_to_a1(13), "N")
        self.assertEqual(auto_upload.col_index_to_a1(15), "P")
        self.assertEqual(auto_upload.col_index_to_a1(25), "Z")
        self.assertEqual(auto_upload.col_index_to_a1(26), "AA")

    def test_escape_drive_query(self) -> None:
        self.assertEqual(
            auto_upload.escape_drive_query(r"Raman's\Ep01.mp4"),
            r"Raman\'s\\Ep01.mp4",
        )

    def test_parse_tags_strips_hash_and_deduplicates(self) -> None:
        tags = auto_upload.parse_tags("#Kerala #malayalamshorts #kerala #scrollx")
        self.assertEqual(tags, ["Kerala", "malayalamshorts", "scrollx"])

    def test_parse_tags_respects_char_limit(self) -> None:
        many_tags = " ".join(f"#verylongtagname_{i:03d}" for i in range(50))
        tags = auto_upload.parse_tags(many_tags)
        joined = ",".join(tags)
        self.assertLessEqual(len(joined), auto_upload.MAX_YOUTUBE_TAGS_CHARS)
        self.assertGreater(len(tags), 5)


class SheetAndDriveTests(unittest.TestCase):
    def test_find_first_ready_row_picks_first_ready_case_insensitive(self) -> None:
        mock_sheets = MagicMock()
        rows = [
            SAMPLE_HEADERS,
            _make_row("15", "15.mp4", "Title 15", "Posted", "Posted", "Posted"),
            [],
            _make_row("16", "16_AC.mp4", "Title 16", " ready ", "Pending"),
            _make_row("17", "17_Ep01.mp4", "Title 17", "Ready", "Pending"),
        ]
        mock_sheets.spreadsheets().values().get().execute.return_value = {"values": rows}

        result = auto_upload.find_first_ready_row(mock_sheets, "sheet123", "Schedule")
        self.assertIsNotNone(result)
        row_num, header_idx, row_dict = result
        self.assertEqual(row_num, 4)
        self.assertEqual(header_idx["Status"], 12)
        self.assertEqual(row_dict["Video_ID"], "16")
        self.assertEqual(row_dict["Drive_File_Name"], "16_AC.mp4")

    def test_find_first_ready_row_returns_none_when_none_ready(self) -> None:
        mock_sheets = MagicMock()
        rows = [
            SAMPLE_HEADERS,
            _make_row("1", "1.mp4", "Title 1", "Posted", "Posted"),
        ]
        mock_sheets.spreadsheets().values().get().execute.return_value = {"values": rows}

        self.assertIsNone(
            auto_upload.find_first_ready_row(mock_sheets, "sheet123", "Schedule")
        )

    def test_respect_schedule_skips_future_rows_and_picks_due_row(self) -> None:
        mock_sheets = MagicMock()
        ist = timezone(timedelta(hours=5, minutes=30))
        now_ist = datetime(2027, 1, 1, 13, 30, tzinfo=ist)  # 1:30 PM IST
        rows = [
            SAMPLE_HEADERS,
            _make_row(
                "20",
                "20_ep04.mp4",
                "Ep 04",
                "Ready",
                schedule_iso="2027-01-01T17:30:00+05:30",  # 5:30 PM IST (future!)
            ),
            _make_row(
                "19",
                "19_ep03.mp4",
                "Ep 03",
                "Ready",
                schedule_iso="2027-01-01T06:00:00+05:30",  # 6:00 AM IST (overdue -> due!)
            ),
        ]
        mock_sheets.spreadsheets().values().get().execute.return_value = {"values": rows}

        result = auto_upload.find_first_ready_row(
            mock_sheets,
            "sheet123",
            "Schedule",
            respect_schedule=True,
            now=now_ist,
            grace_minutes=45,
        )
        self.assertIsNotNone(result)
        row_num, _, row_dict = result
        self.assertEqual(row_num, 3)
        self.assertEqual(row_dict["Video_ID"], "19")

    def test_respect_schedule_returns_none_when_all_ready_rows_are_future(self) -> None:
        mock_sheets = MagicMock()
        ist = timezone(timedelta(hours=5, minutes=30))
        now_ist = datetime(2027, 1, 1, 13, 30, tzinfo=ist)  # 1:30 PM IST
        rows = [
            SAMPLE_HEADERS,
            _make_row(
                "20",
                "20_ep04.mp4",
                "Ep 04",
                "Ready",
                schedule_iso="2027-01-01T17:30:00+05:30",  # 5:30 PM IST
            ),
        ]
        mock_sheets.spreadsheets().values().get().execute.return_value = {"values": rows}

        self.assertIsNone(
            auto_upload.find_first_ready_row(
                mock_sheets,
                "sheet123",
                "Schedule",
                respect_schedule=True,
                now=now_ist,
                grace_minutes=45,
            )
        )

    def test_respect_schedule_allows_within_grace_window(self) -> None:
        mock_sheets = MagicMock()
        ist = timezone(timedelta(hours=5, minutes=30))
        now_ist = datetime(2027, 1, 1, 5, 50, tzinfo=ist)  # 5:50 AM IST (10m before 6:00)
        rows = [
            SAMPLE_HEADERS,
            _make_row(
                "20",
                "20_ep04.mp4",
                "Ep 04",
                "Ready",
                schedule_iso="2027-01-01T06:00:00+05:30",
            ),
        ]
        mock_sheets.spreadsheets().values().get().execute.return_value = {"values": rows}

        result = auto_upload.find_first_ready_row(
            mock_sheets,
            "sheet123",
            "Schedule",
            respect_schedule=True,
            now=now_ist,
            grace_minutes=45,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result[2]["Video_ID"], "20")

    def test_find_drive_file_raises_when_missing(self) -> None:
        mock_drive = MagicMock()
        mock_drive.files().list().execute.return_value = {"files": []}
        with self.assertRaises(FileNotFoundError):
            auto_upload.find_drive_file(mock_drive, "folder123", "missing.mp4")

    def test_update_sheet_statuses_maps_correct_a1_cells(self) -> None:
        mock_sheets = MagicMock()
        header_idx = {name: i for i, name in enumerate(SAMPLE_HEADERS)}
        auto_upload.update_sheet_statuses(
            mock_sheets,
            "sheet123",
            "Schedule",
            17,
            header_idx,
            {"Status": "Posted", "YouTube_Status": "Posted", "Facebook_Status": "Posted"},
        )
        call_kwargs = mock_sheets.spreadsheets().values().batchUpdate.call_args.kwargs
        body = call_kwargs["body"]
        self.assertEqual(body["valueInputOption"], "USER_ENTERED")
        self.assertEqual(
            body["data"],
            [
                {"range": "'Schedule'!M17", "values": [["Posted"]]},
                {"range": "'Schedule'!N17", "values": [["Posted"]]},
                {"range": "'Schedule'!P17", "values": [["Posted"]]},
            ],
        )


class PipelineTests(unittest.TestCase):
    @patch("auto_upload.build_google_services")
    @patch("auto_upload.build_google_credentials")
    @patch("auto_upload.download_drive_file")
    @patch("auto_upload.upload_to_youtube")
    @patch("auto_upload.upload_to_facebook_page")
    def test_dry_run_skips_download_upload_and_sheet_write(
        self,
        mock_fb_upload,
        mock_yt_upload,
        mock_download,
        mock_creds,
        mock_services,
    ) -> None:
        mock_sheets = MagicMock()
        mock_drive = MagicMock()
        mock_youtube = MagicMock()
        mock_services.return_value = (mock_sheets, mock_drive, mock_youtube)
        mock_sheets.spreadsheets().values().get().execute.return_value = {
            "values": [SAMPLE_HEADERS, _make_row("16", "16.mp4", "Title 16", "Ready")]
        }
        mock_drive.files().list().execute.return_value = {
            "files": [{"id": "drive_id_16", "name": "16.mp4", "size": "1048576"}]
        }

        rc = auto_upload.run_pipeline(_make_config(dry_run=True))
        self.assertEqual(rc, 0)
        mock_download.assert_not_called()
        mock_yt_upload.assert_not_called()
        mock_fb_upload.assert_not_called()
        mock_sheets.spreadsheets().values().batchUpdate.assert_not_called()

    @patch("auto_upload.build_google_services")
    @patch("auto_upload.build_google_credentials")
    @patch("auto_upload.download_drive_file")
    @patch("auto_upload.upload_to_youtube")
    @patch("auto_upload.upload_to_facebook_page")
    def test_full_pipeline_updates_youtube_and_facebook_statuses(
        self,
        mock_fb_upload,
        mock_yt_upload,
        mock_download,
        mock_creds,
        mock_services,
    ) -> None:
        mock_sheets = MagicMock()
        mock_drive = MagicMock()
        mock_youtube = MagicMock()
        mock_services.return_value = (mock_sheets, mock_drive, mock_youtube)
        mock_sheets.spreadsheets().values().get().execute.return_value = {
            "values": [SAMPLE_HEADERS, _make_row("17", "17.mp4", "Title 17", "Ready")]
        }
        mock_drive.files().list().execute.return_value = {
            "files": [{"id": "drive_id_17", "name": "17.mp4", "size": "2097152"}]
        }
        mock_download.side_effect = lambda _drv, _fid, dst: Path(dst).write_bytes(b"mp4") or dst
        mock_yt_upload.return_value = "yt_abc123"
        mock_fb_upload.return_value = "fb_xyz999"

        cfg = _make_config(fb_page_id="123456", fb_page_access_token="fb_token")
        rc = auto_upload.run_pipeline(cfg)
        self.assertEqual(rc, 0)
        mock_yt_upload.assert_called_once()
        mock_fb_upload.assert_called_once()

        batch_calls = mock_sheets.spreadsheets().values().batchUpdate.call_args_list
        self.assertEqual(len(batch_calls), 2)
        first_data = batch_calls[0].kwargs["body"]["data"]
        second_data = batch_calls[1].kwargs["body"]["data"]
        self.assertEqual(
            first_data,
            [
                {"range": "'Schedule'!M2", "values": [["Posted"]]},
                {"range": "'Schedule'!N2", "values": [["Posted"]]},
            ],
        )
        self.assertEqual(
            second_data,
            [
                {"range": "'Schedule'!M2", "values": [["Posted"]]},
                {"range": "'Schedule'!P2", "values": [["Posted"]]},
            ],
        )

    @patch("auto_upload.build_google_services")
    @patch("auto_upload.build_google_credentials")
    @patch("auto_upload.download_drive_file")
    @patch("auto_upload.upload_to_youtube")
    def test_skips_download_and_youtube_if_already_posted_and_no_fb(
        self,
        mock_yt_upload,
        mock_download,
        mock_creds,
        mock_services,
    ) -> None:
        mock_sheets = MagicMock()
        mock_drive = MagicMock()
        mock_youtube = MagicMock()
        mock_services.return_value = (mock_sheets, mock_drive, mock_youtube)
        mock_sheets.spreadsheets().values().get().execute.return_value = {
            "values": [
                SAMPLE_HEADERS,
                _make_row("17", "17.mp4", "Title 17", "Ready", yt_status="Posted"),
            ]
        }
        mock_drive.files().list().execute.return_value = {
            "files": [{"id": "drive_id_17", "name": "17.mp4", "size": "1024"}]
        }

        rc = auto_upload.run_pipeline(_make_config())
        self.assertEqual(rc, 0)
        mock_download.assert_not_called()
        mock_yt_upload.assert_not_called()
        batch_data = mock_sheets.spreadsheets().values().batchUpdate.call_args.kwargs["body"]["data"]
        self.assertEqual(batch_data, [{"range": "'Schedule'!M2", "values": [["Posted"]]}])

    def test_facebook_resumable_upload_sequence(self) -> None:
        with patch("auto_upload.requests.post") as mock_post:
            mock_post.side_effect = [
                MagicMock(
                    ok=True,
                    json=lambda: {
                        "upload_session_id": "sess_1",
                        "video_id": "fb_vid_1",
                        "start_offset": "0",
                        "end_offset": "5",
                    },
                ),
                MagicMock(
                    ok=True,
                    json=lambda: {"start_offset": "5", "end_offset": "5"},
                ),
                MagicMock(
                    ok=True,
                    json=lambda: {"success": True},
                ),
            ]
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp = Path(tmp_dir) / "video.mp4"
                tmp.write_bytes(b"12345")
                vid = auto_upload.upload_to_facebook_page(
                    tmp,
                    "Video Title",
                    "Video Caption",
                    _make_config(fb_page_id="999", fb_page_access_token="tok"),
                )

            self.assertEqual(vid, "fb_vid_1")
            self.assertEqual(mock_post.call_count, 3)

    def test_load_config_validates_missing_vars(self) -> None:
        with patch.dict("os.environ", {}, clear=True), patch("auto_upload.load_dotenv"):
            with self.assertRaises(RuntimeError):
                auto_upload.load_config()

    def test_resolve_fb_caption_priority(self) -> None:
        self.assertEqual(
            auto_upload.resolve_fb_caption(
                {"FB_IG_Caption_Full": "Full FB", "Caption_Under_100_Words": "Short"}
            ),
            "Full FB",
        )
        self.assertEqual(
            auto_upload.resolve_fb_caption(
                {
                    "FB_IG_Caption_Full": "",
                    "Caption_Under_100_Words": "Short",
                    "Hashtags_Lowercase": "#kerala #scrollx",
                }
            ),
            "Short\n\n#kerala #scrollx",
        )

    def test_upload_to_youtube_builds_snippet_and_retries_transient_error(self) -> None:
        class FakeHttpError(Exception):
            def __init__(self, status: int) -> None:
                super().__init__(f"HTTP {status}")
                self.resp = MagicMock(status=status)

        fake_http_mod = MagicMock()
        fake_errors_mod = MagicMock()
        fake_errors_mod.HttpError = FakeHttpError
        fake_googleapiclient = MagicMock(http=fake_http_mod, errors=fake_errors_mod)

        mock_request = MagicMock()
        mock_request.next_chunk.side_effect = [
            FakeHttpError(503),
            (None, {"id": "yt_video_99"}),
        ]
        mock_youtube = MagicMock()
        mock_youtube.videos().insert.return_value = mock_request

        row = {
            "YouTube_Title": "Test Title #shorts",
            "YouTube_Description": "Test Description",
            "Hashtags_Lowercase": "#kerala #scrollx",
        }
        with patch.dict(
            sys.modules,
            {
                "googleapiclient": fake_googleapiclient,
                "googleapiclient.http": fake_http_mod,
                "googleapiclient.errors": fake_errors_mod,
            },
        ), patch("auto_upload.time.sleep") as mock_sleep, tempfile.TemporaryDirectory() as tmp_dir:
            video = Path(tmp_dir) / "sample.mp4"
            video.write_bytes(b"mp4bytes")
            vid = auto_upload.upload_to_youtube(mock_youtube, video, row, _make_config())

        self.assertEqual(vid, "yt_video_99")
        mock_sleep.assert_called_once_with(2)
        insert_kwargs = mock_youtube.videos().insert.call_args.kwargs
        self.assertEqual(insert_kwargs["part"], "snippet,status")
        self.assertEqual(insert_kwargs["body"]["snippet"]["tags"], ["kerala", "scrollx"])
        self.assertEqual(insert_kwargs["body"]["status"]["privacyStatus"], "public")
        self.assertFalse(insert_kwargs["body"]["status"]["selfDeclaredMadeForKids"])

    def test_get_fb_page_token_exchange_and_expiry(self) -> None:
        with patch("get_fb_page_token.requests.get") as mock_get:
            mock_get.side_effect = [
                MagicMock(ok=True, json=lambda: {"access_token": "long_user_tok"}),
                MagicMock(
                    ok=True,
                    json=lambda: {
                        "data": [{"id": "page_123", "name": "Scrollx", "access_token": "page_tok"}]
                    },
                ),
                MagicMock(ok=True, json=lambda: {"data": {"expires_at": 0}}),
            ]
            long_tok = get_fb_page_token.exchange_for_long_lived_user_token(
                "app1", "sec1", "short_tok"
            )
            pages = get_fb_page_token.fetch_page_tokens(long_tok)
            expiry = get_fb_page_token.describe_token_expiry(
                "app1", "sec1", pages[0]["access_token"]
            )
        self.assertEqual(long_tok, "long_user_tok")
        self.assertEqual(pages[0]["id"], "page_123")
        self.assertEqual(expiry, "Never")


if __name__ == "__main__":
    unittest.main()
