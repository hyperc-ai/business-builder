from __future__ import annotations

import asyncio
import collections
import csv
import fnmatch
import hashlib
import io
import json
import math
import os
import pathlib
import re
import secrets
import shutil
import stat
import sys
import threading
import time
import urllib.parse
import zlib
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from . import db, p34

router = APIRouter()

ROOT = str(pathlib.Path(__file__).resolve().parent.parent)


RUN_S = 180
EXPORT_S = 900
WAIT_S = 300
WAIT_DEFAULT, WAIT_MAX = 4, 20
POLL_S = 0.15
WAITERS_MAX = 16
TOOL_SLOTS, EXPORT_SLOTS = 2, 1
PENDING_BUSINESS, PENDING_ALL = 4, 12
ABANDON_S = 30
RETRY_MS = 1500
ERROR_KEEP_S = 30
CACHE_KEPT, CACHE_BYTES = 200, 24_000_000
STALE_REFRESH_S = 600
IN_PROCESS_MB = 1024
LIMITS = {"rows_max": 1000, "points_max": 20000, "sample_max": 200_000, "groups_max": 2000, "out_bytes": 4_000_000}
MIB = 1024 * 1024
EXPECT_BASE, EXPECT_MIN, EXPECT_MAX = 256 * MIB, 384 * MIB, 1536 * MIB
NEED_MIN, CAP_MIN = 384 * MIB, 1024 * MIB
INTERACTIVE_CAP = 5120 * MIB
SORTED_MAX = 100_000
EXPORT_ROWS_MAX = 5_000_000
FILTERS_MAX = 20
COLUMNS_MAX = 60
EXPORT_COLUMNS_MAX = 300
EXPORT_READER = 2 * MIB
EXPORT_BATCH = 65536
VALUE_MAX = 500
RAW_ENTRIES, RAW_S = 200_000, 2.0
RAW_TOP_S, RAW_TOP_TTL = 1.0, 300.0
RAW_LIST_TTL, RAW_KEPT = 60.0, 64
RAW_LIMIT_DEFAULT, RAW_LIMIT_MAX = 100, 500
RAW_DEPTH = 64
HEAD_BYTES = 64 * 1024
GZ_READ_MAX = 8 * MIB
OUTLINE_MAX = 2_000_000
OUTLINE_LINES, OUTLINE_DEPTH = 200, 4
PREVIEW_ROWS = 50
PARQUET_ROWS, PARQUET_COLS = 20, 30
PARQUET_GROUP_MAX = 4_000_000
SCAN_BYTES = 4 * MIB
SCAN_CHUNK = 64 * 1024
SCAN_ROWS = 1000
SOURCE_MAX = 200_000
CELL_MAX = 200
CHUNK = MIB
MASK_CHUNK = 4096
MASK_OVERLAP = 2048
MASK_REACH = 1024
CATALOG_SLOTS = 2
CATALOG_KEPT = 64
EXPORT_KEEP_S = 3600
EXPORTS_KEPT = 3
SCOPES = ("history", "task", "labelled", "sent", "all")
FILTER_OPS = ("eq", "ne", "lt", "le", "gt", "ge", "contains", "ncontains", "in", "nin", "null", "notnull")
PERS = ("deal", "row")
OUTCOME_YS = ("profit", "profit_per_unit")
AGGS = ("count", "sum", "mean", "median", "min", "max", "nunique")
SERIES_AGGS = ("mean", "median", "sum", "count", "min", "max", "band")
AGG_WORDS = {"count": "Count", "sum": "Sum", "mean": "Mean", "median": "Median", "min": "Min", "max": "Max",
             "nunique": "Distinct values", "band": "Band (10th–90th percentile)", "": "Automatic"}
REFS = ("learned", "sent", "all", "recent")
SOURCE_IDS = ("notes", "description", "p34", "features", "schema", "labels", "pack")
BLOCKED = ("session-cookies*", "cookies*", ".env*", "*.pem", "*.key", "id_rsa*", "*credential*", "*secret*",
           "*vault*", "*token*.json", "*password*")
LINK_PARTS = {"url", "uri", "link", "href", "links", "urls"}


WORDS: dict[str, Any] = {
    "title": "Advanced Analytics",
    "intro": ("Explore this business's data as an analyst would: every column and what it means, statistics, "
              "samples, quick analysis tools, zoomable plots, the menus, the sales lanes, one item's history and "
              "the raw files the collectors fetched. Nothing here changes the business, starts a robot or spends "
              "anything."),
    "read_only": "Read only",
    "read_only_tip": "This view only reads: no robot, no P34 fit, nothing written into the business folder",
    "views": [
        {"id": "overview", "label": "Overview", "tip": "The tables, the raw files, the key figures and the data checks"},
        {"id": "features", "label": "Features", "tip": "Every column: its role, what it means and its statistics"},
        {"id": "rows", "label": "Rows", "tip": "The rows themselves: filter, sort, sample and export them"},
        {"id": "tools", "label": "Tools", "tip": "Histograms, scatters, correlations, group-bys and more"},
        {"id": "menus", "label": "Menus", "tip": "Each historical menu: its size, prices, takes and outcomes"},
        {"id": "sales", "label": "Sales lanes", "tip": "The sales tape and the outcomes split by where they come from"},
        {"id": "item", "label": "Item history", "tip": "One deal and the same item across menus"},
        {"id": "raw", "label": "Raw files", "tip": "What the collectors fetched, under data/raw"},
    ],
    "agent": {"button": "Analyze with your agent",
              "tip": "A prompt for your own agent (Claude Code, Codex, ChatGPT…) to analyse this data — read only"},
    "dictionary": {"button": "Data dictionary (.md)",
                   "tip": "Every column of every table with its role, type, meaning and statistics, as one Markdown "
                          "file"},
    "guide": {"button": "Analyst guide ↗", "tip": "The guide your agent follows (opens in a new tab)"},
    "status": {"running": "Running", "paused": "DATA is off — paused", "archived": "Archived",
               "needs_user": "Waiting for you", "budget": "Waiting for the robot budget",
               "resources": "Waiting for the machine's resources", "not_started": "Not started"},
    "tables": {
        "menus": {"label": "Menus (history)",
                  "tip": "data/menus — the history P34 learns from: one row per deal and quantity option per "
                         "historical menu (T < 0), maybe with the task rows (T = 0 and menu = 0)"},
        "current_menu": {"label": "Current menu",
                         "tip": "data/current_menu — the task: today's deals, every quantity option (T = 0, menu = 0)"},
        "sales": {"label": "Sales tape", "tip": "data/sales — what sold when, with its price"},
        "catalog": {"label": "Unit catalog",
                    "tip": "data/catalog — one row per key with human-readable columns, for you: never sent to P34"},
    },
    "table_missing": "Not written yet — the robot writes data/{name} during Collect data.",
    "table_link": "data/{file} is a symbolic link — Advanced Analytics does not follow links.",
    "table_unreadable": "The table could not be read — it may be being rewritten; try again in a minute.",
    "download": {"label": "Download original", "tip": "The file exactly as it is in data/ ({size})"},
    "export_table": {"label": "Export", "csv": "CSV", "parquet": "Parquet",
               "tip": f"Export the table — every row ({EXPORT_ROWS_MAX:,} at most), or the rows view's filter — as "
                      "CSV or parquet (a file kept for an hour)"},
    "empty": {"title": "No tables yet",
              "text": ("The robot writes the P34 tables (data/menus, data/current_menu, data/sales, data/catalog) "
                       "during Collect data; they show here then. What the collectors fetched so far is in Raw "
                       "files (data/raw).")},
    "raw": {
        "title": "Raw files",
        "text": "{files}, {size} under data/raw — newest {newest}",
        "text_none": "No raw files yet: the collectors write what they fetch under data/raw.",
        "partial": "at least",
        "tip": "What the collectors fetched (data/raw) — from the newest growth sample; the folders below are walked "
               "now",
        "link": "data/raw is a symbolic link — the raw browser does not follow links.",
        "missing": "There is no data/raw folder yet.",
        "bad_path": "That path is not a path inside data/raw.",
        "never": "Money records and keys are never shown here.",
        "not_found": "No such file or folder under data/raw.",
        "not_file": "That is not a file.",
        "not_dir": "That is not a folder.",
        "blocked": "A credential file (cookies, keys, tokens, passwords…): listed, never shown nor downloaded here.",
        "secret": ("This file holds what looks like a credential ({what}) — it is not downloaded through the app. "
                   "Open it on the workspace machine if you need it."),
        "binary": "A binary file: no text preview.",
        "unpack_bad": "The file could not be unpacked: no text preview.",
        "unpack_part": "The file unpacks only so far (a damaged stream): the part before is shown.",
        "packed": ("This file is packed in a form the scan cannot read ({what}) — it is not downloaded through the "
                   "app. Open it on the workspace machine if you need it."),
        "blocked_inside": ("This archive holds a credential file ({name}) — it is not downloaded through the app. "
                           "Open it on the workspace machine if you need it."),
        "outline_big": "The JSON outline is shown for files up to 2 MB; this one is larger.",
        "outline_bad": "The file is not valid JSON (or nests too deeply) — its head is shown.",
        "parquet_big": "Row group 0 is larger than 4 MB: the schema only.",
        "parquet_bad": "The file could not be read as parquet.",
        "summary": "{dirs} · {files} here",
        "not_utf8": "{n} names here are not valid UTF-8 — they are not shown (open them on the workspace machine).",
        "not_utf8_one": "1 name here is not valid UTF-8 — it is not shown (open it on the workspace machine).",
        "budget": "The folder totals stopped early (a very large tree): they are lower bounds.",
        "columns": {"name": "Name", "size": "Size", "files": "Files", "modified": "Modified", "newest": "Newest",
                    "kind": "Kind"},
        "column_tips": {"name": "The file or folder's name", "size": "Its size on disk",
                        "files": "Files in the folder, its subfolders included",
                        "modified": "When it last changed", "newest": "The newest file in it",
                        "kind": "What the file looks like, from its name"},
        "preview": "Preview", "preview_tip": "The file's first 64 KB (masked), its JSON outline or its first rows",
        "file": "Download", "file_tip": "Download the file as it is",
        "root": "data/raw", "root_tip": "The top of the raw files",
        "sorts": [{"id": "name", "label": "Name"}, {"id": "size", "label": "Size"}, {"id": "mtime", "label": "Modified"}],
        "sort_tip": "Sort the folder's entries",
        "pager": {"prev": "‹ Prev", "next": "Next ›", "prev_tip": "The previous page", "next_tip": "The next page",
                  "range": "{a}–{b} of {n}"},
        "kinds": {"json": "JSON", "jsonl": "JSON lines", "csv": "CSV", "tsv": "TSV", "parquet": "Parquet",
                  "text": "Text", "archive": "Archive", "file": "File"},
        "gz": "{kind} (gzip)",
        "truncated": "The first 64 KB are shown.",
    },
    "state": {"queued": "Waiting for its turn — another analysis is running.",
              "memory": "Waiting for analysis capacity.",
              "running": "Working…"},
    "busy": "Another analysis is running — this one starts when it ends; try again in a few seconds.",
    "oom": "The analysis exceeded its memory limit — narrow it (filters, fewer columns, a sample) and try again.",
    "timeout": "The analysis took longer than {minutes} minutes — narrow it (filters, fewer columns) and try again.",
    "stopped": "Not run: {why}.",
    "no_memory": "The analysis could not obtain memory capacity. Try again when capacity is available.",
    "yielded": "The shared machine needed its memory back — try again when capacity is available.",
    "failed": "The analysis failed ({why}) — try again; if it keeps failing, tell HyperC (Support).",
    "too_big": "The answer is too large — narrow it (filters, fewer columns) and try again.",
    "export_columns": ("An export takes at most {most} columns and this one would hold {n} — choose the columns "
                       "(columns=a,b,c)."),
    "archived": "The business is archived — unarchive it to run new analyses (the answers already made still show).",
    "stale": "From the data as it was at {at} — the tables changed since.",
    "stale_refreshing": "From the data as it was at {at} — the newer answer is being computed.",
    "unreadable": "The tables could not be read just now — one may be being rewritten; try again in a minute.",
    "no_table": "There is no data/{table} yet.",
    "notes": {
        "biased": "",
        "window": "P34 is sent the newest {menus} of the {total} historical menus (your fit data amount: {words}).",
        "window_all": "P34 is sent every historical menu (your fit data amount).",
        "policy": ("Your outcome policy sends P34 observed, calculated and our own outcomes only: speculated and "
                   "not-classified outcomes are blank in what it is sent (the “What P34 is sent” rows)."),
        "blank": ("You leave the outcomes of {methods} blank in what P34 is sent (and their sales rows out): they are "
                  "blank in the “What P34 is sent” rows."),
        "risk": ("Your risk settings ({words}) leave reconstructed outcomes out of what P34 is sent: they are blank "
                 "in the “What P34 is sent” rows, as are the rows of a reference set you switched off."),
    },
    "links": [
        ("History P34 learns from", "history_menus", "The history explorer: each historical menu's deals and outcomes"),
        ("Market history (collected data)", "history?view=data", "The collected data over time"),
        ("Unit catalog", "catalog", "The tables page by page, with each key's rows"),
        ("Data", "data", "Data collection: the robot's status, the files as measured, the collectors"),
    ],
    "kpis": {
        "history": ("History rows", "The rows of data/menus outside the task rows (T = 0 and menu = 0)"),
        "menus": ("Historical menus", "The decision moments in the history"),
        "keys": ("Deals", "Distinct keys in the history — a key names one deal in one menu"),
        "labelled": ("Rows with an outcome", "History rows with a profit — the rest keep a blank profit: an unknown "
                                             "outcome, never 0"),
        "historical_outcomes": ("Historical outcomes", "Profitability of finite labelled historical option rows. "
                                "Profitable: profit > 0; negative: profit < 0. Zero outcomes count in the "
                                "denominator; missing and nonfinite outcomes do not. Includes every outcome source."),
        "classes": ("Deals by outcome", "Each deal's outcome by how it was obtained (the chosen option's, else the "
                                        "best-sourced one)"),
        "t_range": ("T range", "The oldest and the newest T of the history, in {t_unit}"),
        "sales": ("Sales-tape rows", "Rows of data/sales"),
        "features": ("Features", "Numeric menus columns outside the contract — documented: with a meaning in the "
                                 "data dictionary"),
        "task": ("Task rows", "Today's menu: {source}"),
        "lag": ("Label lag", "The newest historical menus with no outcome yet: their horizon ({horizon}) has not passed"),
    },
    "kpi_sub": {
        "labelled": "{share} of the history",
        "classes": "{parts}",
        "features": "{documented} documented",
        "lag": "of the newest menus have no outcome yet",
        "lag_one": "of the newest menus has no outcome yet",
        "history_all": "rows (incl. task rows)",
        "lag_none": "every recent menu has outcomes",
        "task_current": "data/current_menu",
        "task_menus": "the task rows of data/menus",
    },
    "meanings": {
        "text": "{documented} of {features} {have} a meaning in the data dictionary.",
        "text_none": "No features yet.",
        "sources": {
            "notes": ("The robot's column notes", "research/column_definitions.json",
                      "What each column the robot made is, where it comes from, and whether its value was known at the "
                      "decision date"),
            "description": ("The data dictionary of the description", "business_description.md",
                            "The ## Data dictionary sections of the working description the robots work from"),
            "p34": ("The description P34 accepted", "research/P34_DESCRIPTION.md",
                    "What P34 is sent as the business: its own data dictionary"),
            "features": ("The robot's feature notes", "research/features.md",
                         "The robot's notes on its features: where each comes from"),
            "schema": ("The publishing schema", "publish/schema.md",
                       "The data dictionary the robot writes when it publishes the market"),
            "labels": ("The outcome methods", "research/LABELS.md",
                       "How each outcome was obtained: every labelling method (label_method)"),
            "pack": ("The data pack's dictionary", "data/packs/…/DATA_DICTIONARY.md",
                     "The data dictionary of the installed data pack (another market's history)"),
        },
        "rest": "The description (outside its data dictionary)",
        "contract": "The P34 contract",
        "missing": "not written yet",
        "view": "View", "view_tip": "Show this source",
        "none": "Not documented yet",
    },
    "roles": [
        {"id": "contract", "label": "Contract", "tip": "A column of the P34 contract: P34 reads it by its name"},
        {"id": "feature", "label": "Feature",
         "tip": "A numeric menus column outside the contract: P34 learns from it (it must be on the task rows too)"},
        {"id": "provenance", "label": "Provenance",
         "tip": "How an outcome or a sale was obtained (label_source, label_method, sale_source, sale_method): "
                "stripped before P34, never a feature. A P34 that knows the column is told each outcome's class as "
                "profit_source, written into the request from label_source"},
        {"id": "text", "label": "Text",
         "tip": "A text menus column outside the contract: P34 is sent it and refuses it (422) — make it numeric or "
                "drop it"},
        {"id": "link", "label": "Link", "tip": "A web address, for people"},
        {"id": "attribute", "label": "Attribute", "tip": "A catalogue column: for people, never sent to P34"},
        {"id": "column", "label": "Column", "tip": "Another column of the table"},
    ],
    "features": {
        "title": "Features",
        "intro": ("Every column of the table: its role, what it means (from the data dictionary, with its source), "
                  "and its statistics over {over}. A blank profit is an unknown outcome — never 0."),
        "intro_over": {"history": "the history rows", "task": "the task rows (T = 0, menu = 0) of data/{task}",
                       "labelled": "the rows with an outcome (a biased subset)", "sent": "the rows P34 is sent",
                       "all": "every row of data/{table}"},
        "intro_filtered": "{over} that the filters match",
        "columns": {
            "name": ("Column", "The column's name"),
            "role": ("Role", "What P34 does with it"),
            "type": ("Type", "Its type in the file"),
            "meaning": ("Meaning", "What it means, from the data dictionary (its source in the tooltip)"),
            "nulls": ("Blank", "The share of rows where it is blank"),
            "min": ("Min", "The smallest value"),
            "p50": ("Median", "The middle value"),
            "max": ("Max", "The largest value"),
            "mean": ("Mean", "The average (exact over every row)"),
            "std": ("Std", "The standard deviation"),
            "distinct": ("Distinct", "How many different values (exact up to a million)"),
            "hist": ("Spread", "How the values are spread"),
        },
        "search_placeholder": "Search a column or its meaning…",
        "search_tip": "Show only the columns whose name or meaning contains it",
        "undocumented": {"label": "Undocumented only",
                         "tip": "Show only the columns with no meaning in the data dictionary"},
        "running": "Computing the statistics over every row…",
        "sampled": "Quantiles and histograms from a sample of {n} rows; counts, means and extremes cover every row.",
        "sampled_of": ("Quantiles and the histogram come from a sample of {n} of {of} rows; counts, means and extremes "
                       "cover every row."),
        "since": "Since data version {version} ({at}) — blank on the older menus",
        "since_rows": "Since data version {version} ({at}) — missing from the rows written before it",
        "since_tip": "The first data version whose tables list this column: the rows written before it lack it",
        "on_task_no": "Not on the task rows: P34 cannot use it for today's menu",
        "missing_on_task": "A feature on the history but not on the task rows — P34 refuses it",
        "csv": "Download as CSV", "csv_tip": "This list with its statistics as a CSV file",
        "scopes": [{"id": "history", "label": "History"}, {"id": "task", "label": "Task rows"},
                   {"id": "all", "label": "Every row"}],
    },
    "feature": {
        "title": "{column}",
        "hist": "How it is spread, by outcome class",
        "hist_tip": "Each bar's rows split by how their outcome was obtained; “No outcome”: a blank profit",
        "share": "100% shares", "share_tip": "Show each bar's split as shares of the bar",
        "drift": "Over decision time (T)",
        "drift_tip": "Its median, its 10th–90th percentile band and its mean per T, on the history rows",
        "task": "The task rows against the history",
        "task_tip": "Does today's menu look like the history? ({source})",
        "outcome": "Among deals with an outcome (a biased subset)",
        "outcome_tip": ("The outcome per bin of this column, over the deals that have one — only the deals someone "
                        "took or valued: never a measure of what the feature is worth to P34"),
        "selection": "Which deals have an outcome, per bin",
        "selection_tip": "Over every history deal in each bin: how many, the share with an outcome, the share chosen",
        "selection_tip_settled": ("Over the deals of settled menus in each bin (what P34 learns): how many, the share "
                                  "with an outcome, the share chosen — each bin's tip gives its deals in unsettled "
                                  "menus, not counted"),
        "labelled_vs_none": "Deals with an outcome against the others",
        "labelled_vs_none_tip": "How far apart this column is between deals with and without an outcome (SMD)",
        "by_class": "By outcome class",
        "by_class_tip": "Its mean and median per class of outcome",
        "outcome_none": ("No outcome view: {why}."),
        "outcome_why": {"table": "the outcomes are in data/menus", "profit": "the history has no profit column",
                        "labelled": "no history row has an outcome yet"},
        "outcome_reasons": {"not_numeric": "No outcome view: the column is not a number.",
                            "not_menus": "No outcome view: the outcomes are in data/menus.",
                            "no_profit": "No outcome view: the history has no profit column.",
                            "no_labelled": "No outcome view: no history row (or deal) has an outcome yet."},
        "tools": "Open in Tools",
        "copy_api": "Copy API call", "copy_api_tip": "Copy the call that reproduces this answer (curl, with $APP)",
        "log": "Log-spaced bins (x)",
        "log_tip": "Bins spaced on a log10 scale of the values above 0 (zero and below are counted apart); the plot's "
                   "“Log y” scales the counts",
    },
    "rows": {
        "title": "Rows",
        "matched": "{matched} of {total} {match}",
        "matched_all": "{total}",
        "sampled": "A random sample of {n} (seed {seed})",
        "export_label": "Export every matching row",
        "export_tip": f"Every row the filters match ({EXPORT_ROWS_MAX:,} at most), as CSV or parquet — a file kept "
                      "for an hour",
        "csv": "Download these rows (CSV)", "csv_tip": "The rows on this page as a CSV file",
        "sorted_max": "Sorted pages go up to row 100,000; export the rows instead.",
    },
    "scope_label": "Scope", "scope_label_tip": "Which rows of data/menus every view counts",
    "scope": {"history": "History rows", "task": "Task rows (T = 0 and menu = 0)", "labelled": "Rows with an outcome",
              "sent": "What P34 is sent", "all": "Every row"},
    "scope_tips": {"history": "Every row of data/menus but the task rows",
                   "task": "Today's menu: the task rows (T = 0, menu = 0) — the current menu file (data/current_menu) "
                           "when there is one, else the task rows kept in data/menus",
                   "labelled": "History rows with a profit: a biased subset — only the deals someone took or valued",
                   "sent": "The history P34 is sent now: your fit data amount, under your outcome policy",
                   "all": "Every row of the table"},
    "ops": {"eq": "=", "ne": "≠", "lt": "<", "le": "≤", "gt": ">", "ge": "≥", "contains": "contains",
            "ncontains": "does not contain", "in": "is one of", "nin": "is none of", "null": "is blank",
            "notnull": "is not blank"},
    "per": {"deal": "per deal", "row": "per row"},
    "per_tip": ("A deal is a menu's key with one row per quantity option: “per deal” counts each once (the chosen "
                "option's outcome, else the best-sourced one); “per row” counts every option row"),
    "menus": {
        "title": "Menus",
        "intro": "Each historical menu of data/menus: its size, its prices and costs, what was taken and its outcomes.",
        "profile": "From the history's profile ({ago})",
        "profile_none": "The history is not profiled yet: the figures come with the computation below.",
        "profile_filtered": "Exact over the rows the filters match (the history's profile counts every row: not "
                            "shown here).",
        "filtered": ("Filtered — {filters}: every chart and the table count only the rows these filters match; the "
                     "history's profile, which counts every row, is not shown."),
        "rows": "Option rows and deals per menu", "classes_title": "Outcomes by class per menu",
        "prices": "Unit price and unit cost (medians)", "taken": "Taken and with an outcome",
        "profit": "Profit per menu",
        "cycles": "This business's own menus", "cycles_tip": "The menus the app assembled, fitted and traded",
        "open": "Open", "open_tip": "Open this menu in the history explorer",
        "not_recorded": "not recorded",
        "not_recorded_tip": "The history has no historically_chosen column: what was taken is not recorded",
        "lag": "The newest {n} menus have no outcome yet because their horizon ({horizon}) has not passed.",
        "lag_one": "The newest menu has no outcome yet because its horizon ({horizon}) has not passed.",
        "truncated": "The newest {n} of {total} menus are shown.",
        "columns": {"menu": "Menu", "T": "T", "rows": "Rows", "keys": "Deals", "taken": "Taken",
                    "labelled": "With an outcome", "price": "Price (median)", "cost": "Cost (median)",
                    "margin": "Margin (median)", "profit": "Profit"},
        "cycle_columns": {"seq": "Menu", "status": "Status", "created_at": "Opened", "closed_at": "Closed",
                          "rows": "Rows", "keys": "Offers", "fit": "Fit", "trade": "Portfolio"},
    },
    "sales": {
        "title": "Sales lanes",
        "intro": ("The sales tape split by where each sale comes from (sale_source × sale_method), and the history's "
                  "outcomes split by how they were obtained (label_source × label_method)."),
        "lanes": "Sales lanes", "labels": "Outcome lanes",
        "units": "Units sold per T", "revenue": "Revenue per T", "classes_title": "Outcomes by class per T",
        "dims": "Split by", "dims_tip": "One or two text columns of the sales tape",
        "none_sales": "There is no sales tape yet (data/sales).",
        "none_labels": "The history has no outcome columns yet.",
        "lag": "The newest {n} menus have no outcome yet because their horizon ({horizon}) has not passed.",
        "lag_one": "The newest menu has no outcome yet because its horizon ({horizon}) has not passed.",
        "columns": {"lane": "Lane", "rows": "Rows", "deals": "Deals", "keys": "Keys", "units": "Units",
                    "revenue": "Revenue", "price": "Price (10–90%)", "T": "T", "labelled": "With an outcome",
                    "profit": "Profit", "pos": "Share with profit > 0", "chosen": "Chosen"},
    },
    "item": {
        "title": "Item history",
        "intro": ("A key names one deal: one decision moment in one menu. Its item over time comes from a column "
                  "that names the same item across menus — a title, a SKU, a family."),
        "deal": "This deal (one menu)",
        "group": "Item over time",
        "group_tip": "The deals that share this value of {column}, menu by menu",
        "group_tip_none": "Pick a column that names the same item across menus: the deals that share its value, menu "
                          "by menu",
        "not_found": ("This key is in no table: not in the history, today's menu, the sales tape or the catalogue — "
                      "check it, or search for it above."),
        "no_group": ("No column names the same item across menus: this business has no item identity over time — "
                     "each key is its own deal."),
        "categories": "Broader groups — categories, not this item",
        "categories_tip": "Values many deals share in each menu (a grade, a family): the item's kind, not the item",
        "reuse": ("A key of today's menu (T = 0) may reuse a historical id; whether it is the same item is settled "
                  "in discovery, not by the id."),
        "search": {"placeholder": "Search a key or a title…",
                   "tip": "At least 2 characters for the catalogue; press Enter to search the menus' keys (3 or more)"},
        "search_menus": "Search the menus' keys", "search_menus_tip": "Look for the text in the keys of data/menus",
        "short": "Type at least {n} characters.",
        "current_first": "Today's menu",
        "catalog": "In the catalogue", "options": "Its option rows", "current": "On today's menu",
        "sales": "Its sales-tape rows", "predictions": "P34's predictions",
        "predictions_none": "No P34 fit predicted this key.",
        "history": "Open in the history explorer",
        "capped": "The first {n} rows are shown.",
    },
    "items": {"catalog": "catalogue", "menus": "menus", "current": "today's menu", "line": "an item of a line"},
    "picker": {"title": "Find a deal",
               "intro": ("Today's menu's keys first; type part of a key or a title to search the catalogue, or press "
                         "Enter to search the keys of data/menus."),
               "empty": {"current": "Today's menu has no keys yet.",
                         "catalog": "No key or title in the catalogue holds it — press Enter to search the menus' "
                                    "keys.",
                         "menus": "No key of data/menus holds it."}},
    "export": {
        "ready": "{rows} · {size} — ready to download",
        "ready_cut": "The first {rows} of {matched} matching · {size} — ready to download (your limit).",
        "ready_capped": ("The first {rows} of {matched} matching · {size} — ready to download. An export holds at "
                         "most {most} rows: filter (by T or menu, for example) and export the rest in parts."),
        "download": "Download", "download_tip": "Download the export (kept for an hour)",
        "no_scratch": "Exports need the app's own scratch folder, which cannot be made here.",
        "disk": ("Not exported: the machine's disk is short ({free} free) — an export of about {need} would leave "
                 "less than the safe margin."),
        "disk_ws": ("Not exported: your workspace's storage is short ({free}) — an export of about {need} would "
                    "leave less than the safe margin."),
        "gone": "This export is gone (they are kept for an hour) — export again.",
    },
    "dictionary_name": "{slug}-data-dictionary.md",
    "dictionary_unmeasured": ("Statistics not measured yet (the medians and means; min and max come from the file's "
                              "footer where it has one): `GET $APP/api/businesses/{bid}/analyst/features?table={table}"
                              "&hist=0&wait=20`, then fetch this file again."),
    "checks": {"title": "Data checks",
               "intro": ("One pass over the contract columns: what would make P34 refuse the tables, or learn from "
                         "something else than the market."),
               "states": {"ok": "OK", "warn": "Worth a look", "fail": "Fix", "na": "Not applicable"},
               "rows": "Show these rows", "rows_tip": "Open the matching rows in the Rows view"},
    "filters_none": "No filter",
    "bias_line": ("Outcomes exist only for the deals someone took or valued — a biased subset; a blank profit is no "
                  "outcome (unknown), never 0."),
    "labelled_text": "{n} of {of} {have} an outcome",
    "seed": "Seed", "new_sample": "New sample",
    "copy_api": "Copy API call",
    "copy_api_tip": "Copy the call that reproduces this answer (curl, with $APP — never your workspace link)",
}

UNSETTLED_WORDS = {
    "inv_menus": "{u} unsettled (left out{until})",
    "inv_part": "{u} in unsettled menus (left out{until})",
    "inv_menus_learned": "{u} unsettled (learned as open outcomes; the oldest stays unsettled {until})",
    "inv_part_learned": "{u} in unsettled menus (learned as open outcomes; the oldest stays unsettled {until})",
    "outcome_rows": "{n} finite labelled option rows",
    "outcome_metric": "In unsettled menus",
    "outcome_metric_tip": ("Finite labelled option rows of unsettled menus (T above −{h}): sent, left out of the "
                           "summary{until} — P34 leaves those menus out until they are written off"),
    "note": ("{u} of the {total} historical menus are unsettled (T above −{h}): they are sent, and P34 leaves them "
             "out{until}. Every figure here of what P34 learns counts the settled menus and states the unsettled part "
             "apart; hatched bands and Unsettled chips mark them on the charts and tables."),
    "note_learned": ("{u} of the {total} historical menus are unsettled (T above −{h}): P34 learns them as open "
                     "outcomes, so the figures here count them — they stay marked Unsettled, the oldest {until}."),
    "menus_counted": "Of the {of} {unit} in settled menus, {n} carry an outcome",
    "units": {"deal": "deals", "row": "rows"},
    "column": "unsettled",
    "units_cap": {"deal": "Deals", "row": "Rows"},
    "lanes": ("The lanes count what P34 learns — the settled menus. {unit_cap}: {n}; with an outcome: {l}. P34 leaves "
              "the unsettled menus out{until}; the chart hatches their T."),
    "lanes_pending": ("The lanes count every history row sent, the unsettled menus' among them (the hatched T): which "
                      "are unsettled is counted when the lanes are next worked out."),
    "lanes_learned": ("The lanes count every history row sent: {u} of unsettled menus are among them ({l} with an "
                      "outcome), which P34 learns as open outcomes (the hatched T; the oldest stays unsettled "
                      "{until})."),
    "lane_column": "In unsettled menus",
    "lane_column_tip": ("{unit_cap} of the lane in unsettled menus: sent, and left out of the figures beside "
                        "them{until}"),
    "lane_column_tip_learned": ("{unit_cap} of the lane in unsettled menus, counted in the figures beside them: P34 "
                                "learns them as open outcomes (the oldest stays unsettled {until})"),
    "panel": ("The outcome figures here count what P34 learns — the settled menus{task}. {unit_cap}: {n}; with an "
              "outcome: {l}. P34 leaves the unsettled menus (T above −{h}) out{until}{t}."),
    "panel_t": "; on T itself, the hatched bins are theirs",
    "panel_task": ", with the task's {units} (T = 0) beside them, which P34 predicts and never learns from",
    "panel_learned": ("The outcome figures here count every history row in scope, those of unsettled menus (T above "
                      "−{h}) among them: P34 learns them as open outcomes. {u} of unsettled menus are in scope ({l} "
                      "with an outcome; the oldest stays unsettled {until})."),
    "panel_pending": ("The outcome figures here count every history row in scope, those of unsettled menus (T above "
                      "−{h}) among them: which are unsettled is counted when this answer is next worked out."),
    "bin_part": "+{u} in unsettled menus ({l} with an outcome), not counted",
    "bin_part_learned": "{u} of unsettled menus among them ({l} with an outcome)",
    "lag_tip": ("The newest historical menus with no outcome yet: their outcome period{period} has not passed. Not "
                "the write-off horizon: the menus P34 leaves out until they are written off are counted apart as "
                "unsettled"),
    "lag": "The newest {n} menus have no outcome yet: their outcome period{period} has not passed.",
    "lag_one": "The newest menu has no outcome yet: its outcome period{period} has not passed.",
}

CONTRACT_MEANINGS = {
    "key": ("The deal's id: one decision moment of one item — each historical key sits in exactly one historical "
            "menu; a T = 0 key may reuse a historical id"),
    "menu": "The menu (decision moment) the row belongs to; 0 on the task rows",
    "T": "Decision time, relative: below 0 in the history, 0 for today's menu (one consistent unit, the T unit)",
    "qty": "The quantity of this option: every executable quantity is its own row",
    "unit_cost": "The landed cost per unit",
    "unit_price": "The sale price per unit",
    "T_lead": "The lead time: how many T steps until the bought units are available",
    "historically_available": "Whether the option could be taken then — 0 marks a row the robot generated (never chosen)",
    "historically_chosen": "The option the business actually took (at most one per menu and key)",
    "profit": ("The realized profit of the row — blank when unknown, never 0: a blank is an unknown outcome, not "
               "missing data to fill; never on the task rows"),
    "profit_source": ("Where the row's profit comes from, in P34's words (observed, calculated, estimated, own). The app "
                      "writes it into each request from label_source: a column of this name in the tables is not used"),
    "price": "The price of the sale",
    "unit_holding_cost": "The cost per unit in stock per T step",
    "unit_fee": "Charged once on every unit ordered, at order time — one value per key",
    "T_signal_delay": "How many T steps after the sale it becomes known",
    "label_source": "How the row's outcome was obtained: observed, calculated, speculated or ours",
    "label_method": "The method that labelled the outcome — its id in research/LABELS.md",
    "sale_source": "How the sale was obtained: observed, calculated, speculated or ours",
    "sale_method": "The method that produced the sale row — its id in research/LABELS.md",
}
SALES_T = "The period of the sale (0 or below), absolute"

CHECKS = {
    "duplicates": "Rows with the same menu, key and qty",
    "key_menus": "A key on one date is one order: menus of one T offering it are pooled, and two choices for it "
                 "there are refused; at several T each (key, T) is a line item of its own (the P34 contract)",
    "task_rule": "Task rows have T = 0 and menu = 0; history has T < 0 and menu ≠ 0 — both markings must agree",
    "one_chosen": "historically_chosen marks at most one option per menu and key",
    "chosen_available": "historically_available = 0 marks a generated row: it is never chosen",
    "task_profit": "Today's menu never carries an outcome",
    "qty": "Every qty is above 0, and the options are ints or floats, never mixed",
    "menu_size": "P34's applicability asks at least 100 genuinely different choices in every menu",
    "features": "A feature with one value, or none, tells P34 nothing",
    "text_columns": "A non-numeric menus column outside the contract is sent to P34 and refused (422)",
    "task_columns": "A feature must be on the history and on the task rows, and the task rows add no other column",
    "sales_rows": "Sales have T at most 0 and qty above 0",
    "sales_fee": "unit_fee is charged once per ordered unit: one value per key",
    "sales_keys": "The share of the tape's keys that no menu offers",
    "zero_fill": ("An outcome nobody knows stays blank, never 0 — many outcomes of exactly 0 look zero-filled "
                  "(skills/p34-biased-history.md)"),
    "finite": "A feature holds numbers: ±∞ is not one — the statistics leave it out",
}

def _p(name: str, label: str, kind: str, tip: str, *, of: str | None = None, default: Any = None,
       choices: list | None = None, lo: Any = None, hi: Any = None, required: bool = False,
       empty: str | None = None) -> dict:
    d = {"name": name, "label": label, "kind": kind, "of": of, "choices": choices, "default": default, "tip": tip,
         "required": required}
    if lo is not None:
        d["min"] = lo
    if hi is not None:
        d["max"] = hi
    if empty is not None:
        d["empty_label"] = empty
    return d


def _choices(ids: tuple, words: dict) -> list[dict]:
    return [{"id": i, "label": words.get(i, i)} for i in ids]


_PER = _p("per", "Count", "choice", WORDS["per_tip"], default="deal", choices=_choices(PERS, WORDS["per"]))
_Y = _p("y", "Outcome", "choice", "Profit, or profit per unit (profit / qty when qty > 0)", default="profit",
        choices=[{"id": "profit", "label": "Profit"}, {"id": "profit_per_unit", "label": "Profit per unit"}])
TOOLS = [
    {"id": "hist", "label": "Histogram",
     "text": "How the values of one numeric column are spread: the rows per bin, split by a text column if you like.",
     "tip": "Count the rows per bin of a numeric column",
     "params": [_p("x", "Column", "column", "The numeric (or time) column to count", of="numtime", required=True),
                _p("bins", "Bins", "number", "How many bars (5–200)", default=40, lo=5, hi=200),
                _p("log", WORDS["feature"]["log"], "bool", WORDS["feature"]["log_tip"], default=False),
                _p("by", "Split by", "column", "A text column: one series per value (8 at most, the rest as other), "
                                               "or “class”: the outcome class", of="text"),
                _p("clip", "Clip outliers", "bool", "Bins from the 1st to the 99th percentile; the rows outside are "
                                                    "counted below and above", default=True)]},
    {"id": "scatter", "label": "Scatter",
     "text": "Two numeric columns against each other, with their correlations and a straight-line fit.",
     "tip": "Plot one column against another",
     "params": [_p("x", "X", "column", "The column across", of="numtime", required=True),
                _p("y", "Y", "column", "The column up", of="numtime", required=True),
                _p("color", "Colour by", "column", "A text column (8 values at most, the rest as other), or "
                                                   "“class”: the outcome class", of="text"),
                _p("n", "Points", "number", "How many points at most (a random sample beyond)", default=5000,
                   lo=100, hi=LIMITS["points_max"]),
                _p("seed", "Seed", "number", "The random sample's seed: the same seed gives the same points",
                   default=1, lo=0, hi=2 ** 31 - 1)]},
    {"id": "corr", "label": "Correlations",
     "text": ("How the numeric columns move together, the strongest pairs, each one with profit among deals with an "
              "outcome (a biased subset), and its gap between deals with and without one."),
     "tip": "The correlation matrix of the numeric columns",
     "params": [_p("columns", "Columns", "columns", "The numeric columns, comma-separated (40 at most; empty: "
                                                    "profit, the contract's and the most complete features)", of="num",
                   empty="Profit, the contract's and the most complete features"),
                _p("method", "Method", "choice", "Pearson: straight-line; Spearman: by rank (any monotone relation)",
                   default="pearson", choices=[{"id": "pearson", "label": "Pearson"},
                                               {"id": "spearman", "label": "Spearman"}]),
                _p("n", "Sample", "number", "Rows sampled at most", default=LIMITS["sample_max"], lo=1000,
                   hi=LIMITS["sample_max"]), _PER, _Y]},
    {"id": "groupby", "label": "Group by",
     "text": "Rows grouped by one or two columns: their count, or a numeric column's sum, mean, median…",
     "tip": "Group the rows by one or two columns",
     "params": [_p("by", "Group by", "columns", "One or two columns, comma-separated (a numeric one with many "
                                                "values goes into 20 quantile bins)", of="any", required=True),
                _p("y", "Value", "column", "The column to aggregate — numeric for sum, mean, median, min and max, "
                                           "any for count and distinct values (empty: the rows)", of="any"),
                _p("agg", "Aggregate", "choice", "How the value is summed up per group (count with a value: the "
                                                 "rows where it is present)", default="count",
                   choices=[{"id": a, "label": AGG_WORDS[a]} for a in AGGS]),
                _p("top", "Groups", "number", "How many groups at most", default=50, lo=1, hi=200),
                _p("sort", "Order", "choice", "By the value (largest first) or by the group",
                   default="value", choices=[{"id": "value", "label": "By value"}, {"id": "key", "label": "By group"}])]},
    {"id": "series", "label": "Over time",
     "text": "A numeric column over T (or another axis): its mean, median, sum, count, extremes or its 10–90% band.",
     "tip": "Follow a column over decision time",
     "params": [_p("x", "Along", "column", "The axis: T, or another numeric or time column", of="numtime",
                   default="T"),
                _p("y", "Value", "column", "A numeric column (empty: the rows)", of="num"),
                _p("agg", "Aggregate", "choice", "How each step is summed up — band: the 10th, 50th and 90th "
                                                 "percentiles; automatic: the mean of the value, or the rows when "
                                                 "there is no value", default=None,
                   choices=[{"id": "", "label": AGG_WORDS[""]}, *({"id": a, "label": AGG_WORDS[a]} for a in SERIES_AGGS)]),
                _p("by", "Split by", "column", "A text column: one line per value (6 at most, the rest as other)",
                   of="text"),
                _p("buckets", "Steps", "number", "How many steps at most along the axis", default=600, lo=10,
                   hi=LIMITS["groups_max"])]},
    {"id": "values", "label": "Value counts",
     "text": "The most frequent values of a column, with their share.",
     "tip": "Count each value of a column",
     "params": [_p("x", "Column", "column", "Any column", of="any", required=True),
                _p("top", "Values", "number", "How many values at most", default=50, lo=1, hi=200)]},
    {"id": "skew", "label": "Today against history",
     "text": ("Per column — P34's cost and price, then every feature —, how far today's menu is from the history P34 "
              "learns from: the standardized mean difference and the PSI, and the columns missing on either side."),
     "tip": "Compare the task rows with the history, column by column",
     "params": [_p("columns", "Columns", "columns", "The numeric columns to compare, comma-separated (empty: "
                                                    "unit_cost, unit_price, T_lead and every feature)", of="num",
                   empty="Every feature and the contract's prices"),
                _p("ref", "Against", "choice", "The history to compare with — by default the menus P34 learns "
                                               "from: those it is sent whose write-off is behind them (settled), "
                                               "or all it is sent once P34 learns unsettled menus too",
                   default="learned",
                   choices=[{"id": "learned", "label": "What P34 learns from"},
                            {"id": "sent", "label": "What P34 is sent"}, {"id": "all", "label": "All the history"},
                            {"id": "recent", "label": "The newest 10 menus"}])]},
    {"id": "outcome", "label": "Outcome by a feature",
     "text": ("A feature's quantile bins: among deals with an outcome (a biased subset) their profit, beside which "
              "deals have one — never a measure of what the feature is worth to P34."),
     "tip": "The outcome per bin of a feature, with the selection beside it",
     "params": [_p("x", "Feature", "column", "The numeric column to bin", of="num", required=True), _PER, _Y,
                _p("outcome_bins", "Bins", "number", "Quantile bins of the feature (2–50; equal edges merge)",
                   default=10, lo=2, hi=50)]},
    {"id": "checks", "label": "Data checks",
     "text": "One pass over the contract columns: duplicates, markings, chosen rows, quantities, menu sizes, features, "
             "outcomes filled with 0, ±∞ values and the sales tape.",
     "tip": "Check the tables against the P34 contract", "params": []},
]
TOOL_IDS = tuple(t["id"] for t in TOOLS)



def _biz(bid: str) -> dict:
    b = db.business(bid)
    if not b:
        raise HTTPException(404, "unknown business")
    return b


def _clean(obj: Any) -> Any:
    from .analyst_child import _clean as clean
    return clean(obj)


def _dumps(obj: Any) -> bytes:
    return json.dumps(obj, allow_nan=False, separators=(",", ":"), ensure_ascii=False).encode("utf-8", "replace")


def _json(obj: Any, status: int = 200) -> Response:
    return Response(_dumps(_clean(obj)), status_code=status, media_type="application/json")


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _exact(n: Any) -> str:
    return f"{int(n or 0):,}"


def _n(n: Any, one: str, many: str, fmt: Any = None) -> str:
    return f"{(fmt or _exact)(n)} {one if _num(n) == 1 else many}"


def _size(n: Any) -> str:
    from .datastream import _size as s
    return s(n)


def _ago(ts: Any) -> str:
    from .datastream import _ago as ago
    return ago(ts, time.time()) if ts else ""


def _clock(ts: Any) -> str:
    if not ts:
        return ""
    t = time.gmtime(float(ts))
    same = time.gmtime()[:3] == t[:3]
    return time.strftime("%H:%M UTC" if same else "%d %b %H:%M UTC", t)


def _params(b: dict) -> dict:
    p = b.get("params") or {}
    return db.jload(p, {}) or {} if isinstance(p, str) else p


def _slug(b: dict) -> str:
    from .businesses import _slug as slug
    return slug(b.get("name") or "business")


def _hash(text: Any) -> str:
    return hashlib.sha1(str(text or "").encode("utf-8", "replace")).hexdigest()[:16]


def _int(v: Any, default: int, lo: int, hi: int) -> int:
    try:
        x = int(float(v))
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, x))


def _bool(v: Any, default: bool = False) -> bool:
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on", "y", "t")


def child_mode() -> bool:
    """The tools run in a child process unless HCB_ANALYST_CHILD=off (the tests: in this process, still through the job manager)."""
    return os.environ.get("HCB_ANALYST_CHILD", "on").strip().lower() not in ("off", "0", "false", "no")



_LOOSE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(pass(?:word|wort|phrase)|client[ _-]?secret|(?:api|access|auth)[ _-]?(?:key|token)|"
    r"private[ _-]?key|secret[ _-]?key)(?![A-Za-z0-9_])((?:[ \t]+[A-Za-z][A-Za-z0-9_-]{0,30}){1,4})"
    r"[\"']?[ \t]*[:=][ \t]*[\"']?([^\s\"'`,;<>]{1,256})")


def _loose(text: str) -> list[dict]:
    from . import secretscan
    out, names = [], None
    for m in _LOOSE.finditer(text):
        v = m.group(3)
        if "://" in v or not secretscan.credential_like(v):
            continue
        names = secretscan.own_names() if names is None else names
        if v.strip("\"'`").rstrip(".,;:!?)]}").lower() in names:
            continue
        out.append({"kind": "password", "start": m.start(), "end": m.end(),
                    "hint": " ".join(m.group(1).split()).lower()})
    return out


def _find(text: str, vals: list[str]) -> tuple[list[dict], bool]:
    """(every credential in `text` the view must not show — secretscan.find's and _loose's, overlapping ones merged into one span —, whether find() came back full: HITS_MAX hits, others possibly left out)."""
    from . import secretscan
    hits = secretscan.find(text, values=vals)
    full = len(hits) >= secretscan.HITS_MAX
    extra = _loose(text) if text else []
    if not extra:
        return hits, full
    merged: list[dict] = []
    for h in sorted([*hits, *extra], key=lambda x: (x["start"], -x["end"])):
        if merged and h["start"] < merged[-1]["end"]:
            merged[-1] = {**merged[-1], "end": max(merged[-1]["end"], h["end"])}
        else:
            merged.append(dict(h))
    return merged, full or len(merged) >= secretscan.HITS_MAX


def _scan(text: str, values: list[str]) -> list[dict]:
    for i in range(0, max(len(text), 1), SCAN_CHUNK):
        hits, _full = _find(text[i:i + SCAN_CHUNK + MASK_OVERLAP], values)
        if hits:
            return hits
    return []


def _mask_window(w: str, cut: int, at_end: bool, vals: list[str]) -> tuple[str, int]:
    """One window of _mask: (the window with every credential that STARTS before its trusted edge blanked, where its cut is now)."""
    from . import secretscan
    trusted = len(w) if at_end else len(w) - MASK_REACH
    for _ in range(16):
        hits, full = _find(w, vals)
        mine = [h for h in hits if h["start"] < trusted]
        if not mine:
            if not full:
                return w, cut
            break
        for h in reversed(mine):
            a, z = h["start"], h["end"]
            w = w[:a] + secretscan.MASK + w[z:]
            delta = len(secretscan.MASK) - (z - a)
            if a < cut:
                cut = cut + delta if z <= cut else a + len(secretscan.MASK)
            trusted += delta
        if not full:
            return w, cut
    return secretscan.MASK, -1


def _mask(text: Any, values: list[str] | None = None) -> str:
    from . import secretscan, sizing
    s = "" if text is None else str(text)
    if not s:
        return s
    vals = secretscan.own_values() if values is None else values
    out: list[str] = []
    pos, carry = 0, ""
    while carry or pos < len(s):
        take = max(0, MASK_CHUNK + MASK_OVERLAP - len(carry))
        w = carry + s[pos:pos + take]
        pos += take
        at_end = pos >= len(s)
        w, cut = _mask_window(w, len(w) if at_end else MASK_CHUNK, at_end, vals)
        if cut < 0:
            out.append(w)
            carry = ""
            continue
        out.append(w[:cut])
        carry = "" if at_end else w[cut:]
    return sizing.mask_cart_links("".join(out))



_lock = threading.RLock()
_footers: "collections.OrderedDict[str, tuple]" = collections.OrderedDict()
FOOTERS_KEPT = 32


def _root(b: dict) -> str:
    return os.path.realpath(b["folder"])


def _is_link(p: str | pathlib.Path) -> bool:
    try:
        return stat.S_ISLNK(os.lstat(p).st_mode)
    except OSError:
        return False


def _paths(b: dict) -> dict[str, pathlib.Path | None]:
    root = pathlib.Path(_root(b))
    out: dict[str, pathlib.Path | None] = {}
    data_link = _is_link(root / "data")
    for n in p34.TABLES:
        p = None if data_link else p34.table_path(root, n)
        out[n] = None if p is not None and _is_link(p) else p
    return out


def _links(b: dict) -> dict[str, str]:
    root = pathlib.Path(_root(b))
    out = {}
    for n in p34.TABLES:
        for ext in (".parquet", ".csv", ".jsonl", ".json"):
            p = root / "data" / f"{n}{ext}"
            if _is_link(p) or (_is_link(root / "data") and os.path.exists(p)):
                out[n] = p.name
                break
    return out


def _kind_of(t: Any) -> str:
    """num | bool | time | text | other — an arrow type (a dictionary as its values)."""
    import pyarrow as pa
    if pa.types.is_dictionary(t):
        t = t.value_type
    if pa.types.is_boolean(t):
        return "bool"
    if pa.types.is_integer(t) or pa.types.is_floating(t) or pa.types.is_decimal(t):
        return "num"
    if pa.types.is_timestamp(t) or pa.types.is_date(t) or pa.types.is_time(t):
        return "time"
    if pa.types.is_string(t) or pa.types.is_large_string(t) or getattr(pa.types, "is_string_view", lambda x: False)(t):
        return "text"
    return "other"


def _type_text(t: Any) -> str:
    import pyarrow as pa
    return f"dictionary<{t.value_type}>" if pa.types.is_dictionary(t) else str(t)


def _less(a: Any, b: Any) -> bool:
    try:
        return a < b
    except TypeError:
        return False


def _footer(path: pathlib.Path | None) -> dict | None:
    if path is None or path.suffix != ".parquet":
        return None
    sig = p34.file_sig(path)
    with _lock:
        hit = _footers.get(str(path))
        if hit and hit[0] == sig:
            _footers.move_to_end(str(path))
            return hit[1]
    try:
        import pyarrow.parquet as pq
        with _open_regular(path) as fh:
            pf = pq.ParquetFile(fh, pre_buffer=False)
            md, schema = pf.metadata, pf.schema_arrow
        names = list(schema.names)
        out = {"rows": int(md.num_rows), "row_groups": int(md.num_row_groups),
               "rg0_bytes": int(md.row_group(0).total_byte_size) if md.num_row_groups else 0, "names": names,
               "types": {f.name: _type_text(f.type) for f in schema}, "kinds": {f.name: _kind_of(f.type) for f in schema},
               "nulls": {}, "min": {}, "max": {}, "bytes": {}, "has_stats": {}}
        for g in range(md.num_row_groups):
            rg = md.row_group(g)
            for i in range(rg.num_columns):
                c = rg.column(i)
                n = c.path_in_schema.split(".")[0]
                out["bytes"][n] = out["bytes"].get(n, 0) + int(c.total_uncompressed_size or 0)
                st = c.statistics
                if st is None:
                    out["has_stats"][n] = False
                    continue
                out["has_stats"].setdefault(n, True)
                if st.has_null_count:
                    out["nulls"][n] = out["nulls"].get(n, 0) + int(st.null_count)
                else:
                    out["has_stats"][n] = False
                if st.has_min_max:
                    lo, hi = st.min, st.max
                    if isinstance(lo, float) and math.isnan(lo) or isinstance(hi, float) and math.isnan(hi):
                        continue
                    if n not in out["min"] or _less(lo, out["min"][n]):
                        out["min"][n] = lo
                    if n not in out["max"] or _less(out["max"][n], hi):
                        out["max"][n] = hi
    except Exception:
        return None
    with _lock:
        _footers[str(path)] = (sig, out)
        _footers.move_to_end(str(path))
        while len(_footers) > FOOTERS_KEPT:
            _footers.popitem(last=False)
    return out


def _cut(v: Any, n: int = 80) -> Any:
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    if isinstance(v, str) and len(v) > n:
        return v[:n] + "…"
    return v


def _footer_stats(fo: dict | None, name: str) -> dict | None:
    """{nulls, min, max} of one column from the footer (null without statistics)."""
    if not fo or not fo["has_stats"].get(name):
        return None
    return {"nulls": fo["nulls"].get(name), "min": _cut(fo["min"].get(name)), "max": _cut(fo["max"].get(name))}


def _measured(bid: str) -> dict:
    r = db.q1("SELECT measured FROM data_status WHERE business_id=?", (bid,)) or {}
    return db.jload(r.get("measured"), {}) or {}


def _schemas(b: dict) -> dict | None:
    from . import datastream
    paths = _paths(b)
    if any(p is not None and not _regular(p) for p in paths.values()):
        return None
    info = datastream.tables(_root(b), _measured(b["id"]))
    if info is None:
        return None
    out = {}
    for n, t in info.items():
        p = paths.get(n)
        if p is None:
            continue
        fo = _footer(p)
        if fo is not None:
            kinds, types = dict(fo["kinds"]), dict(fo["types"])
        else:
            num = set(t.get("numeric") or [])
            kinds = {c: ("num" if c in num else "text") for c in t["columns"]}
            types = {c: ("number" if c in num else "text") for c in t["columns"]}
        rows = t.get("rows")
        if rows is None:
            rows = _seen_rows(p)
        out[n] = {"format": t["format"], "columns": list(t["columns"]), "kinds": kinds, "types": types,
                  "rows": rows, "bytes": t.get("bytes"), "path": p, "footer": fo}
    return out


_rows_seen: "collections.OrderedDict[tuple, int]" = collections.OrderedDict()
ROWS_SEEN_KEPT = 256


def _seen_rows(path: pathlib.Path | None) -> int | None:
    if path is None:
        return None
    sig = p34.file_sig(path)
    with _lock:
        return _rows_seen.get(sig) if sig else None


def _note_rows(job: "Job", out: dict) -> None:
    sigs = job.entry_key[-1] if isinstance(job.entry_key[-1], tuple) else ()
    by = {n: s for n, s in zip(job.reads, sigs) if s}
    got: dict[str, Any] = {}
    if isinstance(out.get("tables"), dict):
        got.update(out["tables"])
    t = out.get("table") if isinstance(out.get("table"), str) else None
    if job.params.get("rows") == "task" and out.get("task_source") == "current_menu" and t != "current_menu":
        t = None
    for k in ("rows_total", "total"):
        if t and k in out and t not in got:
            got[t] = out[k]
    with _lock:
        for n, rows in got.items():
            if n in by and isinstance(rows, int) and not isinstance(rows, bool) and rows >= 0:
                _rows_seen[tuple(by[n])] = rows
                _rows_seen.move_to_end(tuple(by[n]))
        while len(_rows_seen) > ROWS_SEEN_KEPT:
            _rows_seen.popitem(last=False)


def _features(sch: dict | None) -> list[str]:
    t = (sch or {}).get("menus")
    if not t:
        return []
    return [c for c in t["columns"] if c not in p34.NOT_FEATURES and t["kinds"].get(c) in ("num", "bool")]


def _is_link_col(name: str) -> bool:
    return bool(set(re.split(r"[^a-z0-9]+", name.lower())) & LINK_PARTS)


def role(table: str, name: str, kind: str) -> str:
    if table in ("menus", "current_menu"):
        if name in p34.LABEL_COLS:
            return "provenance"
        if name in p34.CONTRACT_MENU_COLS:
            return "contract"
        return "feature" if kind in ("num", "bool") else "text"
    if table == "sales":
        if name in p34.SALE_COLS:
            return "provenance"
        if name in p34.CONTRACT_SALES_COLS:
            return "contract"
        return "link" if _is_link_col(name) else "column"
    if name == "key":
        return "contract"
    return "link" if _is_link_col(name) else "attribute"



class Bad(HTTPException):

    def __init__(self, text: str):
        super().__init__(400, text)


LIST_PARAMS = frozenset({"by", "columns"})


def _query(request: Request) -> dict:
    """The query string as {name: str} plus `f` (every filter, the one name that repeats)."""
    out: dict[str, Any] = {}
    f: list[str] = []
    for k, v in request.query_params.multi_items():
        if k == "f":
            f.append(v)
        elif k not in out:
            out[k] = v
        elif k in LIST_PARAMS:
            out[k] = f"{out[k]},{v}" if str(out[k]).strip() and str(v).strip() else (out[k] or v)
        else:
            raise Bad(f"{k}: give it once (only f= repeats; a column list is comma-separated, e.g. by=a,b).")
    out["f"] = f
    return out


_OP_AT = re.compile(r":[ \t]*(" + "|".join(FILTER_OPS) + r")[ \t]*(?=:|$)", re.I)


def _split_filter(s: str, cols: list[str], table: str) -> tuple[str, str, str]:
    names = set(cols)
    hits = list(_OP_AT.finditer(s))
    for exact in (True, False):
        for m in hits:
            col = s[:m.start()] if exact else s[:m.start()].strip()
            if col in names:
                return col, m.group(1).lower(), s[m.end() + 1:] if m.end() < len(s) else ""
    if hits and s[:hits[0].start()].strip():
        raise Bad(f"No column {s[:hits[0].start()][:80]} in {table}.")
    known = max((c for c in cols if s.startswith(c + ":")), key=len, default=None)
    if known is None:
        parts = s.split(":", 1)
        if len(parts) < 2 or not parts[0].strip():
            raise Bad(f"A filter is column:op:value — “{s[:60]}” is not one.")
        raise Bad(f"No column {parts[0][:80]} in {table}.")
    op = s[len(known) + 1:].split(":", 1)[0].strip().lower()
    raise Bad(f"Unknown filter op {op[:40]} — one of {', '.join(FILTER_OPS)}.")


def _filters(raw: list[str], t: dict, table: str) -> list[list[str]]:
    """`f=<column>:<op>:<value>` → [[column, op, value]] (_split_filter); the column must be the table's, the op one of FILTER_OPS."""
    out = []
    for f in raw or []:
        if not f:
            continue
        if len(out) >= FILTERS_MAX:
            raise Bad(f"At most {FILTERS_MAX} filters.")
        col, op, val = _split_filter(str(f), t["columns"], table)
        if op not in ("null", "notnull") and val == "":
            raise Bad(f"The filter on {col} needs a value.")
        if len(val) > VALUE_MAX:
            raise Bad(f"A filter's value is at most {VALUE_MAX} characters.")
        out.append([col, op, val if op not in ("null", "notnull") else ""])
    return out


_OF = {"num": ("num", "bool"), "text": ("text", "bool", "other"), "time": ("time",), "numtime": ("num", "bool", "time"),
       "any": ("num", "bool", "time", "text", "other")}
_OF_WORDS = {"num": "a numeric column", "text": "a text column", "time": "a time column",
             "numtime": "a numeric or time column", "any": "a column"}


def _column(q: dict, name: str, t: dict, table: str, of: str = "any", *, default: str | None = None,
            required: bool = False) -> str | None:
    v = (q.get(name) or "").strip() or default
    if not v:
        if required:
            raise Bad(f"{name}: name {_OF_WORDS[of]} of {table}.")
        return None
    if v not in t["columns"]:
        if default is not None and v == default and not required:
            return None
        raise Bad(f"No column {v} in {table}.")
    if t["kinds"].get(v) not in _OF[of]:
        raise Bad(f"{name}: {v} is not {_OF_WORDS[of]}.")
    return v


def _columns(q: dict, name: str, t: dict, table: str, of: str = "any", *, most: int = COLUMNS_MAX,
             default: list | None = None, required: bool = False) -> list[str] | None:
    raw = q.get(name)
    if raw is None or not str(raw).strip():
        if required:
            raise Bad(f"{name}: name one column of {table} or more (comma-separated).")
        return [c for c in default if c in t["columns"]] if default else None
    cols = list(dict.fromkeys(c.strip() for c in str(raw).split(",") if c.strip()))
    if len(cols) > most:
        raise Bad(f"{name}: at most {_n(most, 'column', 'columns')}.")
    for c in cols:
        if c not in t["columns"]:
            raise Bad(f"No column {c} in {table}.")
        if t["kinds"].get(c) not in _OF[of]:
            raise Bad(f"{name}: {c} is not {_OF_WORDS[of]}.")
    return cols


def _choice(q: dict, name: str, choices: tuple, default: str) -> str:
    v = (q.get(name) or "").strip().lower() or default
    if v not in choices:
        raise Bad(f"{name}: one of {', '.join(choices)}.")
    return v


def _float(q: dict, name: str) -> float | None:
    v = q.get(name)
    if v is None or str(v).strip() == "":
        return None
    f = _num(v)
    if f is None:
        raise Bad(f"{name}: a number.")
    return f


def _range(q: dict, a: str = "lo", b: str = "hi") -> dict:
    """{a, b} of a zoom (each optional), a below b — lo/hi an x range, t_lo/t_hi the feature drift's T range."""
    lo, hi = _float(q, a), _float(q, b)
    if lo is not None and hi is not None and not lo < hi:
        raise Bad(f"{a} must be below {b}.")
    return {k: v for k, v in ((a, lo), (b, hi)) if v is not None}


def _table(q: dict, sch: dict, default: str = "menus") -> tuple[str, dict]:
    name = (q.get("table") or "").strip() or default
    if name not in p34.TABLES:
        raise Bad(f"table: one of {', '.join(p34.TABLES)}.")
    t = sch.get(name)
    if t is None:
        raise HTTPException(404, WORDS["no_table"].format(table=name))
    return name, t


def _scope(q: dict, table: str, default: str = "history") -> str:
    """The rows' scope: menus only (the sales tape and the catalogue count every row; current_menu is all task)."""
    if table != "menus":
        return "all"
    return _choice(q, "rows", SCOPES, default)


def _seed(q: dict) -> int:
    return _int(q.get("seed"), 1, 0, 2 ** 31 - 1)


def spec(b: dict, tool: str, q: dict, sch: dict | None = None) -> dict:
    sch = _schemas(b) if sch is None else sch
    if sch is None:
        raise HTTPException(409, WORDS["unreadable"])
    p: dict[str, Any] = {}
    cols: list[str] = []
    table = "menus"
    common = tool in ("describe", "feature", "outcome", "rows", "hist", "scatter", "corr", "groupby", "series",
                      "values", "export")
    if common:
        table, t = _table(q, sch)
        p["table"] = table
        p["rows"] = _scope(q, table, "history")
        p["f"] = _filters(q.get("f") or [], t, table)
        cols += [f[0] for f in p["f"]]
    elif tool in ("skew", "menus", "lanes", "item", "checks", "keys"):
        need = {"skew": "menus", "menus": "menus", "lanes": None, "item": None, "checks": None, "keys": None}[tool]
        if need and need not in sch:
            raise HTTPException(404, WORDS["no_table"].format(table=need))
        t = sch.get("menus") or {"columns": [], "kinds": {}}
        if tool in ("skew", "menus"):
            p["f"] = _filters(q.get("f") or [], t, "menus")
            cols += [f[0] for f in p["f"]]
    else:
        raise HTTPException(404, f"unknown tool {tool}")
    if tool == "describe":
        p["hist_bins"] = _int(q.get("hist_bins"), 24, 5, 100)
        cols += t["columns"]
    elif tool == "feature":
        x = _column(q, "x", t, table, "any", required=True) if q.get("x") else \
            _column({"x": q.get("column")}, "x", t, table, "any", required=True)
        p.update(x=x, bins=_int(q.get("bins"), 40, 5, 200), log=_bool(q.get("log")),
                 per=_choice(q, "per", PERS, "deal"), y=_choice(q, "y", OUTCOME_YS, "profit"),
                 outcome_bins=_int(q.get("outcome_bins"), 10, 2, 50), **_range(q), **_range(q, "t_lo", "t_hi"))
        cols += [x, "T", "menu", "key", "qty", "profit", "label_source", "historically_chosen"]
    elif tool == "outcome":
        if table != "menus":
            raise Bad("The outcomes are in menus: table=menus.")
        x = _column(q, "x", t, table, "num", required=True)
        p.update(x=x, per=_choice(q, "per", PERS, "deal"), y=_choice(q, "y", OUTCOME_YS, "profit"),
                 outcome_bins=_int(q.get("outcome_bins"), 10, 2, 50))
        cols += [x, "menu", "key", "qty", "profit", "label_source", "historically_chosen"]
    elif tool == "rows":
        c = _columns(q, "columns", t, table, most=COLUMNS_MAX)
        sort = _column(q, "sort", t, table)
        p.update(columns=c, sort=sort, desc=_bool(q.get("desc")), offset=_int(q.get("offset"), 0, 0, 10 ** 9),
                 limit=_int(q.get("limit"), 100, 1, LIMITS["rows_max"]), sample=_int(q.get("sample"), 0, 0,
                                                                                     LIMITS["rows_max"]))
        if sort and p["offset"] + p["limit"] > SORTED_MAX:
            raise Bad(WORDS["rows"]["sorted_max"])
        if p["sample"]:
            p["offset"] = 0
        cols += [sort] if sort else []
        cols += [*(c or t["columns"][:COLUMNS_MAX]), *(("T", "menu") if p["rows"] != "all" else ())]
    elif tool == "export":
        c = _columns(q, "columns", t, table, most=EXPORT_COLUMNS_MAX)
        out = c or list(t["columns"])
        if len(out) > EXPORT_COLUMNS_MAX:
            raise Bad(WORDS["export_columns"].format(most=EXPORT_COLUMNS_MAX, n=_exact(len(out))))
        sort = _column(q, "sort", t, table)
        limit = q.get("limit")
        p.update(columns=c, sort=sort, desc=_bool(q.get("desc")),
                 limit=_int(limit, EXPORT_ROWS_MAX, 1, EXPORT_ROWS_MAX) if limit not in (None, "") else None,
                 format=_choice(q, "format", ("csv", "parquet"), "csv"))
        cols += [sort] if sort else []
        cols += ("T", "menu") if p["rows"] != "all" else ()
    elif tool == "hist":
        x = _column(q, "x", t, table, "numtime", required=True)
        by = (q.get("by") or "").strip()
        if by == "class":
            if table != "menus":
                raise Bad("by=class: the outcome class is in menus.")
        else:
            by = _column(q, "by", t, table, "text")
        p.update(x=x, bins=_int(q.get("bins"), 40, 5, 200), log=_bool(q.get("log")), by=by or None,
                 clip=_bool(q.get("clip"), True), **_range(q))
        cols += [x, *(("profit", "label_source") if by == "class" else (by,))]
    elif tool == "scatter":
        x, y = (_column(q, "x", t, table, "numtime", required=True),
                _column(q, "y", t, table, "numtime", required=True))
        color = (q.get("color") or "").strip()
        if color and color != "class":
            color = _column(q, "color", t, table, "text")
        elif color == "class" and table != "menus":
            raise Bad("color=class: the outcome class is in menus.")
        p.update(x=x, y=y, color=color or None, n=_int(q.get("n"), 5000, 10, LIMITS["points_max"]))
        cols += [x, y, color if color and color != "class" else None,
                 *(("profit", "label_source") if color == "class" else ())]
    elif tool == "corr":
        c = _columns(q, "columns", t, table, "num", most=40)
        p.update(columns=c, method=_choice(q, "method", ("pearson", "spearman"), "pearson"),
                 n=_int(q.get("n"), LIMITS["sample_max"], 1000, LIMITS["sample_max"]),
                 per=_choice(q, "per", PERS, "deal"), y=_choice(q, "y", OUTCOME_YS, "profit"))
        cols += c or [x for x in t["columns"] if t["kinds"].get(x) in ("num", "bool")][:40]
    elif tool == "groupby":
        by = _columns(q, "by", t, table, most=2, required=True)
        agg = _choice(q, "agg", AGGS, "count" if not (q.get("y") or "").strip() else "mean")
        y = _column(q, "y", t, table, "any" if agg in ("count", "nunique") else "num")
        if agg not in ("count",) and not y:
            raise Bad(f"agg={agg} needs y: {'a column' if agg == 'nunique' else 'a numeric column'}.")
        p.update(by=by, y=y, agg=agg, top=_int(q.get("top"), 50, 1, 200),
                 sort=_choice(q, "sort", ("value", "key"), "value"))
        cols += [*by, y]
    elif tool == "series":
        x = _column(q, "x", t, table, "numtime", default="T")
        if not x:
            raise Bad(f"x: name a numeric or time column of {table} (it has no T).")
        y = _column(q, "y", t, table, "num")
        agg = _choice(q, "agg", SERIES_AGGS, "mean" if y else "count")
        if agg != "count" and not y:
            raise Bad(f"agg={agg} needs y: a numeric column.")
        p.update(x=x, y=y, agg=agg, by=_column(q, "by", t, table, "text"),
                 buckets=_int(q.get("buckets"), 600, 2, LIMITS["groups_max"]), **_range(q))
        cols += [x, y, p["by"]]
    elif tool == "values":
        x = _column(q, "x", t, table, "any", required=True)
        p.update(x=x, top=_int(q.get("top"), 50, 1, 200))
        cols += [x]
    elif tool == "skew":
        feats = _features(sch)
        nums = [x for x in t["columns"] if t["kinds"].get(x) in ("num", "bool")]
        c = _columns(q, "columns", t, "menus", "num", most=max(1, len(nums)))
        p.update(columns=c, ref=_choice(q, "ref", REFS, REFS[0]))
        if _bool(q.get("ratio")):
            p["ratio"] = True
        from .analyst_child import SKEW_CONTRACT
        cols += ["T", "menu", *(c or [*SKEW_CONTRACT, *feats])]
    elif tool == "menus":
        p.update(per=_choice(q, "per", PERS, "deal"), **_range(q))
        cols += ["T", "menu", "key", "qty", "unit_cost", "unit_price", "historically_chosen",
                 "historically_available", "profit", "label_source"]
    elif tool == "lanes":
        st = sch.get("sales") or {"columns": [], "kinds": {}}
        by = _columns(q, "by", st, "sales", "text", most=2) if st["columns"] else None
        p.update(by=by or [c for c in ("sale_source", "sale_method") if c in st["columns"]],
                 per=_choice(q, "per", PERS, "deal"), part=_choice(q, "part", ("both", "sales", "labels"), "both"),
                 **_range(q))
        cols += ["key", "T", "qty", "price", *p["by"], "profit", "label_source", "label_method", "menu"]
    elif tool == "item":
        key = (q.get("key") or "").strip()
        if not key:
            raise Bad("key: the deal's key.")
        if len(key) > 300:
            raise Bad("key: at most 300 characters.")
        group = (q.get("group") or "").strip() or None
        if group and not any(group in (sch.get(n) or {}).get("columns", []) for n in ("catalog", "menus")):
            raise Bad(f"group: no column {group} in catalog or menus.")
        gt = _choice(q, "group_table", ("catalog", "menus", "any"), "any") if group else "any"
        p.update(key=key, group=group, group_table=None if gt == "any" else gt, rows_max=500)
        cols += ["key", "menu", "T", "qty", "profit", group]
    elif tool == "keys":
        p.update(q=(q.get("q") or "").strip()[:100], limit=_int(q.get("limit"), 20, 1, 50), source="menus")
        cols += ["key", "menu", "T"]
    elif tool == "checks":
        cols += ["key", "menu", "T", "qty", "profit", "historically_chosen", "historically_available"]
    if tool in ("describe", "feature", "outcome", "rows", "scatter", "corr", "hist", "series", "skew", "menus",
                "export", "lanes", "item", "checks", "groupby", "values"):
        p["seed"] = _seed(q)
    out_cols = (p.get("columns") or list(t["columns"])) if tool == "export" else None
    return {"tool": tool, "params": p, "reads": _reads(tool, p, sch), "table": table,
            "columns": [c for c in dict.fromkeys(cols) if c], **({"out": out_cols} if out_cols is not None else {})}


def _reads(tool: str, p: dict, sch: dict) -> tuple[str, ...]:
    if tool in ("item", "checks"):
        names = p34.TABLES
    elif tool == "keys":
        names = ("menus",)
    elif tool == "lanes":
        names = ("sales", "menus")
    elif tool == "skew":
        names = ("menus", "current_menu")
    elif tool == "feature":
        t = p.get("table", "menus")
        names = (t, "current_menu") if t == "menus" else (t,)
    else:
        t = p.get("table", "menus")
        names = (t, "current_menu") if t == "menus" and p.get("rows") == "task" else (t,)
    return tuple(n for n in names if n in sch)



class Job:
    """One computation: queued (its turn, the broker's lock, memory) → running → settled (`result`)."""

    def __init__(self, key: tuple, base: tuple, b: dict, sp: dict, as_of: dict, nbytes: int):
        self.key, self.base, self.bid = key, base, b["id"]
        self.entry_key = key
        self.reads = tuple(sp.get("reads") or ())
        self.tool, self.params, self.table = sp["tool"], sp["params"], sp["table"]
        owner = None if b.get("status") in ("paused", "archived") else b["id"]
        self.owner = owner
        self.broker = f"analyst-{self.tool}-{self.table}" + ("" if owner else f"-{b['id'][-6:]}")
        self.as_of, self.bytes = as_of, int(nbytes or 0)
        self.state, self.message = "queued", WORDS["state"]["queued"]
        self.admission: dict = {}
        self.created = self.polled = time.time()
        self.started_at: float | None = None
        self.cancelled = False
        self.fixed = False
        self.input: dict = {}
        self.export: dict | None = None
        self.result: tuple | None = None


class Entry:
    """A ready answer: the tool's fields as compact JSON bytes, when, the files' state it was made from."""
    __slots__ = ("key", "base", "body", "at", "as_of", "meta")

    def __init__(self, key: tuple, base: tuple, body: bytes, at: float, as_of: dict, meta: dict):
        self.key, self.base, self.body, self.at, self.as_of, self.meta = key, base, body, at, as_of, meta


_jobs: dict[tuple, Job] = {}
_ready: "collections.OrderedDict[tuple, Entry]" = collections.OrderedDict()
_by_base: dict[tuple, tuple] = {}
_errors: dict[tuple, tuple] = {}
_held = {"bytes": 0, "waiters": 0}
_tool_slots = threading.BoundedSemaphore(TOOL_SLOTS)
_interactive_slots = threading.BoundedSemaphore(1)
_export_slots = threading.BoundedSemaphore(EXPORT_SLOTS)
_broker_locks: dict[str, threading.Lock] = {}
_exports: dict[str, dict] = {}


def cache_clear() -> None:
    """Forget every ready answer, footer, meaning and raw listing (tests)."""
    with _lock:
        _ready.clear()
        _by_base.clear()
        _errors.clear()
        _held["bytes"] = 0
        _footers.clear()
        _meanings_cache.clear()
        _raw_cache.clear()
        _raw_top.clear()
        _cat_cache.clear()
        _rows_seen.clear()


def jobs_clear() -> None:
    """Cancel every queued job and forget them all (tests; a running one ends on its own)."""
    with _lock:
        for j in _jobs.values():
            j.cancelled = True
        _jobs.clear()


def _put(e: Entry) -> None:
    """A ready answer into the LRU — the older answer of the same question goes (its stale copy is this one now); at most CACHE_KEPT entries and CACHE_BYTES between them, the newest always kept."""
    old = _by_base.get(e.base)
    if old is not None and old != e.key:
        _drop_entry(old)
    if e.key in _ready:
        _drop_entry(e.key)
    _ready[e.key] = e
    _by_base[e.base] = e.key
    _held["bytes"] += len(e.body)
    while len(_ready) > 1 and (len(_ready) > CACHE_KEPT or _held["bytes"] > CACHE_BYTES):
        _drop_entry(next(iter(_ready)))


def _drop_entry(key: tuple) -> None:
    e = _ready.pop(key, None)
    if e is None:
        return
    _held["bytes"] -= len(e.body)
    if _by_base.get(e.base) == key:
        del _by_base[e.base]


def _alive(e: Entry) -> bool:
    tok = e.meta.get("token")
    if tok is None:
        return True
    x = _exports.get(tok)
    if x is None or time.time() - x["at"] > EXPORT_KEEP_S - 60:
        return False
    try:
        st = os.lstat(x["path"])
    except OSError:
        return False
    return st.st_ino == x["inode"] and st.st_size == x["size"]


def _dropped(job: Job) -> bool:
    return job.cancelled or time.time() - job.polled > ABANDON_S


def _sigs(sch: dict, reads: tuple) -> tuple:
    return tuple(p34.file_sig(sch[n]["path"]) if n in sch else None for n in reads)


def _as_of(sch: dict, reads: tuple, sigs: tuple) -> dict:
    """data_as_of: {table: {file, modified, rows}} — what the answer was computed from."""
    out = {}
    for n, s in zip(reads, sigs):
        if n in sch and s:
            out[n] = {"file": f"data/{sch[n]['path'].name}", "modified": s[1] / 1e9, "rows": sch[n].get("rows")}
    return out


def _projected(sch: dict, sp: dict) -> int:
    total = 0
    for n in sp["reads"]:
        t = sch.get(n)
        if not t:
            continue
        fo = t.get("footer")
        if fo is None:
            total += 4 * int(t.get("bytes") or 0)
            continue
        sizes = sorted((fo["bytes"].get(c, 0) for c in sp["columns"] if c in fo["bytes"]), reverse=True)
        total += sum(sizes[:6])
        if sp.get("out") is not None and n == sp.get("table"):
            total += _export_bytes(fo, sp["out"])
    return total


def _export_bytes(fo: dict, out: list[str]) -> int:
    k = max(1, len(out))
    per_row = sum(int(fo["bytes"].get(c, 0)) for c in out) / max(1, int(fo.get("rows") or 0))
    batch = min(EXPORT_BATCH, max(4096, EXPORT_BATCH * 8 // k))
    return int(k * EXPORT_READER + 3 * per_row * batch)


def ask(b: dict, sp: dict, sch: dict, *, fresh: bool = False) -> dict:
    sigs = _sigs(sch, sp["reads"])
    base = _base(b, sp)
    key = base + (sigs,)
    now = time.time()
    no_stale = fresh or sp["tool"] in ("export", "keys")
    with _lock:
        for k in [k for k, v in _errors.items() if now - v[0] > ERROR_KEEP_S]:
            del _errors[k]
        e = _ready.get(key)
        if e is not None and not _alive(e):
            _drop_entry(key)
            e = None
        if e is not None:
            _ready.move_to_end(key)
            return {"kind": "ready", "entry": e}
        job = _joinable(key, base)
        if job is not None:
            job.polled = now
        err = _errors.get(key)
        old = None
        if not no_stale and _by_base.get(base) not in (None, key):
            old = _ready.get(_by_base[base])
    if job is not None:
        return {"kind": "stale", "entry": old, "refreshing": True, "job": job} if old else {"kind": "job", "job": job}
    if err is not None:
        return {"kind": "stale", "entry": old, "refreshing": False} if old else \
            {"kind": "error", "at": err[0], "error": err[1], "message": err[2],
             "admission": err[3] if len(err) > 3 else {}}
    if old is not None and now - old.at < STALE_REFRESH_S:
        return {"kind": "stale", "entry": old, "refreshing": False}
    if b.get("status") == "archived":
        if old is not None:
            return {"kind": "stale", "entry": old, "refreshing": False}
        from . import archive
        archive.refuse_if_archived(b, WORDS["archived"])
    job = _start(b, sp, sch, key, base, sigs)
    if job is None:
        return {"kind": "stale", "entry": old, "refreshing": False} if old else {"kind": "busy"}
    return {"kind": "stale", "entry": old, "refreshing": True, "job": job} if old else {"kind": "job", "job": job}


def _joinable(key: tuple, base: tuple) -> Job | None:
    """The job an ask joins (under _lock): the one of its key — or one of the same question still queued with older files, which reads them again before it runs (_recheck): it answers the newer files."""
    job = _jobs.get(key)
    if job is not None and not job.cancelled:
        return job
    for j in _jobs.values():
        if j.base == base and not j.cancelled and not j.fixed and j.state == "queued":
            return j
    return None


def _risk(b: dict) -> dict:
    if not b.get("label_risk"):
        return {}
    risk = p34.risk_of(b)
    if risk:
        from . import recon, risk_cut
        if risk_cut.needs_score(risk):
            risk = {**risk, "scores": recon.scores_sig(b.get("folder") or ".")}
    return risk


SPLIT_TOOLS = ("feature", "outcome", "lanes")


def _settle_h(b: dict, sp: dict) -> int | None:
    if sp.get("tool") not in SPLIT_TOOLS:
        return None
    from . import profile
    return profile.settle_horizon(b["id"], b)


def _learned_ctx(b: dict, sp: dict) -> dict:
    if sp.get("tool") != "skew" or (sp.get("params") or {}).get("ref") != "learned":
        return {}
    try:
        from . import profile, unsettled
        h = profile.settle_horizon(b["id"], b)
        if not h:
            return {}
        return {"settle_horizon": h, **({"unsettled_learned": True} if unsettled.learned(b) else {})}
    except Exception:
        return {}


def _base(b: dict, sp: dict) -> tuple:
    from . import fit_window
    ctx = {"window": p34.anchor_resolved(b.get("folder") or ".", fit_window.of(b)), "policy": p34.policy_of(b)}
    if p34.blank_of(b):
        ctx["blank"] = p34.blank_of(b)
    risk = _risk(b)
    if risk:
        ctx["risk"] = risk
    h = _settle_h(b, sp)
    if h:
        ctx["settle_horizon"] = h
    ctx.update(_learned_ctx(b, sp))
    return (b["id"], sp["tool"], json.dumps(sp["params"], sort_keys=True, separators=(",", ":"), default=str),
            json.dumps(ctx, sort_keys=True, default=str))


def _base_ctx(base: tuple) -> dict:
    """The context a job's key (_base) names — {} when it cannot be read."""
    try:
        ctx = json.loads(base[3])
        return ctx if isinstance(ctx, dict) else {}
    except Exception:
        return {}


def _base_h(base: tuple) -> int | None:
    """The write-off horizon a job's key (_base) names — the one its answer is split by; None without one."""
    try:
        return p34._pos_int(json.loads(base[3]).get("settle_horizon"))
    except Exception:
        return None


def _start(b: dict, sp: dict, sch: dict, key: tuple, base: tuple, sigs: tuple) -> Job | None:
    """A new job and its thread — None (busy) past PENDING_BUSINESS for the business or PENDING_ALL in all."""
    job = Job(key, base, b, sp, _as_of(sch, sp["reads"], sigs), _projected(sch, sp))
    with _lock:
        twin = _joinable(key, base)
        if twin is not None:
            twin.polled = time.time()
            return twin
        if sp["tool"] == "keys":
            for j in _jobs.values():
                if j.bid == b["id"] and j.tool == "keys" and j.state == "queued":
                    j.cancelled = True
        live = list({id(j): j for j in _jobs.values() if not j.cancelled}.values())
        if sum(j.bid == b["id"] for j in live) >= PENDING_BUSINESS or len(live) >= PENDING_ALL:
            return None
        _jobs[key] = job
    try:
        if sp["tool"] == "export":
            job.export = _export_slot(b, sp)
        job.input = _job_input(b, job, sch)
    except BaseException:
        with _lock:
            if _jobs.get(key) is job:
                del _jobs[key]
        raise
    threading.Thread(target=_work, args=(job,), daemon=True, name=f"analyst-{job.tool}").start()
    return job


def _job_input(b: dict, job: Job, sch: dict) -> dict:
    from . import fit_window, ram
    scratch = ram.scratch_dir(b["id"])
    out = {"tool": job.tool, "folder": _root(b),
           "tables": {n: (str(sch[n]["path"]) if n in sch else None) for n in p34.TABLES},
           "params": dict(job.params),
           "limits": {**LIMITS, "seconds": EXPORT_S if job.tool == "export" else RUN_S, "mem_mb": IN_PROCESS_MB},
           "scratch": scratch, "seed": int(job.params.get("seed", 1)),
           "window": p34.anchor_resolved(b.get("folder") or ".", fit_window.of(b)), "policy": p34.policy_of(b),
           "disk": None}
    if p34.blank_of(b):
        out["blank"] = p34.blank_of(b)
    risk = p34.risk_of(b) if b.get("label_risk") else {}
    if risk:
        out["risk"] = risk
    h = _base_h(job.base)
    if h:
        out["settle_horizon"] = h
    if _base_ctx(job.base).get("unsettled_learned") is True:
        out["unsettled_learned"] = True
    if job.export is not None:
        out["params"]["file"] = job.export["path"]
        out["disk"] = job.export.get("disk")
    return out


def _engine(job_input: dict) -> dict:
    """The engine in this process (HCB_ANALYST_CHILD=off: the tests) — analyst_child.run, which never raises."""
    from . import analyst_child
    return analyst_child.run(job_input)


def _take(lock: Any, job: Job, wait_reason: str = "priority") -> bool:
    while True:
        if _dropped(job):
            return False
        left = job.created + WAIT_S - time.time()
        if left <= 0:
            from . import ram
            raise ram.PastDeadline("the analysis queue deadline passed before it started", wait_reason=wait_reason,
                                   waited_s=round(time.time() - job.created, 1))
        if lock.acquire(timeout=min(0.25, left)):
            if _dropped(job):
                lock.release()
                return False
            if time.time() >= job.created + WAIT_S:
                lock.release()
                from . import ram
                raise ram.PastDeadline("the analysis queue deadline passed before it started", wait_reason=wait_reason,
                                       waited_s=round(time.time() - job.created, 1))
            return True


def _work(job: Job) -> None:
    from . import ram
    try:
        out = _run(job)
    except (ram.PastDeadline, ram.HostRefused) as exc:
        out = None if _dropped(job) else _admission_error(exc)
    except Exception as e:
        out = {"error": "other", "message": WORDS["failed"].format(why=type(e).__name__)}
    _settle(job, out)


def _run(job: Job) -> dict | None:
    from . import ram
    interactive = child_mode() and _interactive(job)
    slots = _export_slots if job.tool == "export" else _interactive_slots if interactive else _tool_slots
    with _lock:
        lock = _broker_locks.setdefault(ram.op_key(job.owner, "profile", job.broker), threading.Lock())
    if not _take(lock, job):
        return None
    try:
        if not _take(slots, job, "interactive_slot" if interactive else "priority"):
            return None
        try:
            if child_mode():
                return _in_child(job)
            _recheck(job)
            if _dropped(job):
                return None
            job.state, job.started_at, job.message = "running", time.time(), WORDS["state"]["running"]
            return _engine(job.input)
        finally:
            slots.release()
    finally:
        lock.release()


def _recheck(job: Job) -> None:
    """Right before the run: the files' signatures again — a robot may have rewritten a table while the job waited for its turn or for memory."""
    try:
        if not job.reads:
            return
        b = db.business(job.bid)
        sch = _schemas(b) if b else None
        if sch is None:
            return
        sigs = _sigs(sch, job.reads)
        if sigs == job.key[-1]:
            return
        as_of = _as_of(sch, job.reads, sigs)
        tables = job.input.get("tables")
        for n in job.reads:
            if n in sch and isinstance(tables, dict):
                tables[n] = str(sch[n]["path"])
        job.entry_key, job.as_of = job.base + (sigs,), as_of
        with _lock:
            if _jobs.get(job.entry_key) is None:
                _jobs[job.entry_key] = job
    except Exception:
        return
    finally:
        job.fixed = True


def _watch_wait(job: Job, done: threading.Event) -> None:
    from . import ram
    key = ram.op_key(job.owner, "profile", job.broker)
    marked: list[str] = []
    try:
        while not done.wait(min(0.5, ABANDON_S / 4)):
            if not _dropped(job):
                continue
            bells = []
            with ram._lock:
                for t, w in list(ram._waiting.items()):
                    if w.get("key") == key and t in ram._bells and t not in marked:
                        ram._dropped[t] = "nobody waits for this analysis any more"
                        bells.append(ram._bells[t])
                        marked.append(t)
            for bell in bells:
                bell.set()
    except Exception:
        return
    finally:
        if marked:
            with ram._lock:
                for t in marked:
                    ram._dropped.pop(t, None)


def _sizing(job: Job) -> dict:
    from . import ram
    need = ram.estimate(ram.op_key(job.owner, "profile", job.broker))["need"]
    if need:
        return {"cap": int(max(2 * need, CAP_MIN))}
    expect = int(min(max(EXPECT_BASE + 3 * job.bytes, EXPECT_MIN), EXPECT_MAX))
    return {"expect": expect, "min_need": int(min(expect, NEED_MIN)), "cap": int(max(2 * expect, CAP_MIN))}


def _interactive(job: Job) -> bool:
    """The bounded, host-enabled lane; larger analyses and every export keep the ordinary local queue."""
    from . import host_arbiter, ram
    if job.tool == "export":
        return False
    c = host_arbiter.client()
    limit = min(INTERACTIVE_CAP, c.interactive_limit() * MIB) if c is not None else 0
    if not limit:
        return False
    kw = _sizing(job)
    need = kw.get("expect") or ram.estimate(ram.op_key(job.owner, "profile", job.broker))["need"]
    return bool(need and need <= limit)


def _last_json(text: str | None) -> Any:
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    try:
        return json.loads(lines[-1]) if lines else None
    except ValueError:
        return None


def _admission_fields(details: dict) -> dict:
    """Public diagnostics contain only typed capacity fields, never the host's internal prose or identities."""
    return {k: details[k] for k in ("reason", "wait_reason", "need", "free", "waited_s") if k in details}


def _waiting_words(details: dict) -> str:
    return {"interactive_slot": "Waiting for another analysis to finish.",
            "heavy_slot": "Waiting for a background task to finish.",
            "memory": "Waiting for available memory.",
            "priority": "Waiting for earlier work to start.",
            "measurement": "Waiting for the machine's capacity check.",
            "pressure": "Waiting for memory pressure to ease."}.get(details.get("wait_reason"),
                                                                      WORDS["state"]["memory"])


def _admission_error(exc: Exception) -> dict:
    from . import ram
    details = _admission_fields(getattr(exc, "details", {}))
    if details.get("reason") == "too_big":
        return {"error": "too_big", "message": "This analysis needs more memory than this machine can grant. "
                "Narrow it (filters, fewer columns, a sample) and try again.", "admission": details}
    timed_out = isinstance(exc, ram.PastDeadline) or details.get("waited_s", 0) >= WAIT_S
    message = ("The analysis waited five minutes for capacity and did not start. " if timed_out else
               "The analysis could not start. ") + _waiting_words(details) + " Try again when capacity is available."
    return {"error": "queue_timeout" if timed_out else "capacity_refused", "message": message,
            "admission": details}


def _in_child(job: Job) -> dict | None:
    from . import ram
    job.message = WORDS["state"]["memory"]

    def waiting(details: dict) -> None:
        job.admission = _admission_fields(details)
        job.message = _waiting_words(details)
    done = threading.Event()
    threading.Thread(target=_watch_wait, args=(job, done), daemon=True, name="analyst-wait").start()
    try:
        op = ram.wait_for(business_id=job.owner, kind="profile", name=job.broker, command=f"analyst {job.tool}",
                          max_wait=max(0, job.created + WAIT_S - time.time()), deadline=job.created + WAIT_S,
                          on_wait=waiting,
                          lane="interactive" if job.tool != "export" else None, **_sizing(job))
    except ram.Stopped as e:
        if _dropped(job):
            return None
        return {"error": "stopped", "message": WORDS["stopped"].format(why=str(e) or "stopped")}
    except (ram.PastDeadline, ram.HostRefused) as exc:
        if _dropped(job):
            return None
        return _admission_error(exc)
    finally:
        done.set()
    _recheck(job)
    if _dropped(job):
        ram.finish(op, None, outcome="stopped", reason="nobody waits for this analysis any more")
        return None
    job.state, job.started_at, job.message = "running", time.time(), WORDS["state"]["running"]
    job.input["limits"]["mem_mb"] = max(64, int(op.need / ram.MB))
    env = dict(os.environ)
    if job.input.get("scratch"):
        env["TMPDIR"] = job.input["scratch"]
    seconds = EXPORT_S if job.tool == "export" else RUN_S
    res: dict = {}
    stopped = None
    try:
        res = ram.run_process(op, [sys.executable, "-m", "bizbuilder.analyst_child"],
                              input_text=json.dumps(job.input), timeout=seconds + 15, cwd=ROOT, env=env,
                              stderr_apart=True, keep=LIMITS["out_bytes"] + 65536)
    except ram.Stopped as e:
        stopped = str(e) or "stopped"
    finally:
        end = ram.finish(op, res.get("code"), maxrss=res.get("maxrss", 0),
                         outcome="timeout" if res.get("timed_out") else None if res else "failed",
                         reason="" if res else "the analysis could not start")
    if stopped is not None:
        return {"error": "stopped", "message": WORDS["stopped"].format(why=stopped)}
    if res.get("timed_out"):
        return {"error": "other", "message": WORDS["timeout"].format(minutes=seconds // 60)}
    if end.get("outcome") == "yielded":
        return {"error": "memory", "message": WORDS["yielded"]}
    out = _last_json(res.get("out"))
    if isinstance(out, dict) and ("ok" in out or "error" in out):
        return out
    if res.get("code") in (-9, 137) or end.get("outcome") == "killed_cap":
        return {"error": "too_big", "message": WORDS["oom"]}
    if end.get("outcome") in ram.STOPPED:
        return {"error": "stopped", "message": WORDS["stopped"].format(why=end.get("reason") or "stopped")}
    return {"error": "other", "message": WORDS["failed"].format(why=f"exit {res.get('code')}")}


def _settle(job: Job, out: dict | None) -> None:
    """The job's answer: ready (into the LRU as bytes — an export's file registered), an error (repeated ERROR_KEEP_S), or dropped."""
    now = time.time()
    if out is None:
        res: tuple = ("dropped", None)
    elif out.get("ok"):
        try:
            out = dict(out)
            _read_key(job, out.pop("read", None))
            _note_rows(job, out)
            body = _dumps(_clean(out))
            if len(body) > 2 * LIMITS["out_bytes"]:
                raise ValueError("too big")
            meta = _export_done(job, out) if job.export is not None else {}
            res = ("ready", Entry(job.entry_key, job.base, body, now, job.as_of, meta))
        except Exception as e:
            res = ("error", (now, "too_big" if str(e) == "too big" else "other",
                             WORDS["too_big"] if str(e) == "too big" else WORDS["failed"].format(why=str(e)[:200])))
    else:
        if out.get("error") == "other" and (out.get("timed_out") or out.get("message") == "took too long"):
            secs = EXPORT_S if job.tool == "export" else RUN_S
            out = {**out, "message": WORDS["timeout"].format(minutes=max(1, secs // 60))}
        msg = str(out.get("message") or WORDS["failed"].format(why=out.get("error") or "no answer"))[:1000]
        res = ("error", (now, str(out.get("error") or "other"), msg,
                         _admission_fields(out.get("admission") or {})))
    with _lock:
        if res[0] == "ready":
            _put(res[1])
        elif res[0] == "error":
            for k in {job.key, job.entry_key}:
                _errors[k] = res[1]
        for k in [k for k, j in _jobs.items() if j is job]:
            del _jobs[k]
        job.result, job.state = res, res[0]


def _read_key(job: Job, read: Any) -> None:
    if not isinstance(read, dict) or not job.reads:
        return
    old = job.entry_key[-1] if isinstance(job.entry_key[-1], tuple) else ()
    sigs = list(old) + [None] * (len(job.reads) - len(old))
    as_of = dict(job.as_of)
    changed = False
    for i, n in enumerate(job.reads):
        if n not in read:
            continue
        r = read[n]
        try:
            sig = None if r is None else (str(r[0]), int(r[1]), int(r[2]))
        except (TypeError, ValueError, IndexError):
            continue
        if sig == sigs[i]:
            continue
        sigs[i], changed = sig, True
        if sig is None:
            as_of.pop(n, None)
            continue
        path = pathlib.Path(sig[0])
        fo = _footer(path) if p34.file_sig(path) == sig else None
        as_of[n] = {"file": f"data/{path.name}", "modified": sig[1] / 1e9, "rows": fo["rows"] if fo else None}
    if changed:
        job.entry_key, job.as_of = job.base + (tuple(sigs),), as_of


async def _wait(job: Job, seconds: float) -> None:
    """Wait for `job` up to `seconds`, looking at it every POLL_S (asyncio: no thread held) — at once when WAITERS_MAX requests wait already."""
    if seconds <= 0 or job.result is not None:
        return
    with _lock:
        if _held["waiters"] >= WAITERS_MAX:
            return
        _held["waiters"] += 1
    try:
        end = time.monotonic() + seconds
        while job.result is None and time.monotonic() < end:
            job.polled = time.time()
            await asyncio.sleep(POLL_S)
    finally:
        with _lock:
            _held["waiters"] -= 1


def _after(got: dict) -> dict:
    """A job's answer once it settled (else as it was)."""
    job = got.get("job")
    if got["kind"] != "job" or job is None or job.result is None:
        return got
    kind, val = job.result
    if kind == "ready":
        return {"kind": "ready", "entry": val}
    if kind == "error":
        return {"kind": "error", "at": val[0], "error": val[1], "message": val[2],
                "admission": val[3] if len(val) > 3 else {}}
    return {"kind": "busy"}


def answer(b: dict, tool: str, q: dict, *, wait_s: float = 0.0) -> dict:
    try:
        sch = _schemas(b)
        if sch is None:
            return {"state": "error", "why": WORDS["unreadable"]}
        sp = spec(b, tool, q, sch)
        got = ask(b, sp, sch, fresh=True)
        job = got.get("job")
        if got["kind"] == "job" and job is not None:
            end = time.monotonic() + max(0.0, float(wait_s or 0))
            while job.result is None and time.monotonic() < end:
                job.polled = time.time()
                time.sleep(POLL_S)
            got = _after(got)
        if got["kind"] == "ready":
            return {"state": "ready", "fields": json.loads(got["entry"].body)}
        if got["kind"] == "error":
            return {"state": "error", "why": str(got.get("message") or got.get("error") or "")[:500]}
        if got["kind"] == "busy":
            return {"state": "error", "why": WORDS["busy"]}
        return {"state": "pending"}
    except HTTPException as e:
        return {"state": "error", "why": str(e.detail)[:500]}
    except Exception as e:
        return {"state": "error", "why": f"{type(e).__name__}: {e}"[:500]}



def api_of(bid: str, route: str, params: dict, rename: dict | None = None) -> str:
    pairs: list[tuple[str, str]] = []
    for k, v in params.items():
        if v is None or k == "file":
            continue
        name = (rename or {}).get(k, k)
        if k == "f":
            pairs += [("f", ":".join(str(x) for x in f)) for f in v]
            continue
        if isinstance(v, bool):
            v = "1" if v else "0"
        elif isinstance(v, (list, tuple)):
            if not v:
                continue
            v = ",".join(str(x) for x in v)
        elif isinstance(v, float) and v.is_integer():
            v = int(v)
        pairs.append((name, str(v)))
    qs = urllib.parse.urlencode(pairs, quote_via=urllib.parse.quote, safe=":,")
    path = f"api/businesses/{bid}/analyst" + (f"/{route}" if route else "")
    return path + (f"?{qs}" if qs else "")


def curl_of(api: str) -> str:
    return f"curl -s -H 'X-HCB-Agent: <name>' \"$APP/{api}\""


def _scope_words(p: dict) -> list[str]:
    out = []
    if p.get("table") == "menus" and p.get("rows"):
        out.append(WORDS["scope"][p["rows"]])
    for col, op, val in p.get("f") or []:
        w = WORDS["ops"][op]
        out.append(f"{col} {w}" if op in ("null", "notnull") else
                   f"{col} {w} “{val}”" if op in ("contains", "ncontains", "in", "nin") else f"{col} {w} {val}")
    return out


def _t_label(b: dict) -> str:
    from .history_menus import _clip
    unit = _clip(_params(b).get("t_unit") or "", 40)
    return f"T ({unit})" if unit else "T"


def _axis_name(b: dict, col: Any) -> str | None:
    return _t_label(b) if col == "T" else col


def _bias() -> dict:
    from . import prompts
    blank, judge = "", ""
    try:
        bullets = prompts.study_p34_md([]).split("What it means for this business:\n", 1)[1].split("\n- ")
        flat = [" ".join(x.split()).lstrip("- ") for x in bullets]
        blank = next((x for x in flat if x.startswith("Every outcome that is known")), "")
        judge = next((x for x in flat if "trained on the labelled rows" in x), "")
        judge = judge[judge.index("A model trained"):] if "A model trained" in judge else judge
    except (IndexError, ValueError):
        pass
    return {"bias": WORDS["bias_line"], "biased": prompts.P34_BIASED, "blank": blank, "judge": judge}


def _on_outcomes(tool: str, p: dict) -> bool:
    by = p.get("by")
    cols = [p.get("x"), p.get("y"), *(by if isinstance(by, list) else [by])]
    if tool == "rows":
        cols += p.get("columns") or ["profit"]
    return p.get("table", "menus") == "menus" and ("profit" in cols or by == "class" or p.get("color") == "class")


def _labelled(tool: str, p: dict, d: dict | None) -> dict | None:
    if not isinstance(d, dict):
        return None
    got = d.get("labelled")
    if isinstance(got, dict) and _num(got.get("n")) is not None and _num(got.get("of")) is not None:
        return {"n": int(got["n"]), "of": int(got["of"])}
    of, n = _num(d.get("rows_scanned")), None
    if tool == "hist" and p.get("x") == "profit":
        n = _num(d.get("n"))
        if n is not None:
            n += _num(d.get("infinite")) or 0
        if of is None and n is not None:
            of = n + (_num(d.get("nulls")) or 0)
    elif tool == "scatter" and "profit" in (p.get("x"), p.get("y")):
        n = _num(d.get("n_total"))
    elif tool == "values" and p.get("x") == "profit" and _num(d.get("n")) is not None:
        n, of = _num(d["n"]) - (_num(d.get("nulls")) or 0), _num(d["n"])
    elif tool in ("series", "groupby") and p.get("y") == "profit":
        n = _num(d.get("n_y"))
        groups = [g for g in d.get("groups") or [] if isinstance(g, dict)] if isinstance(d.get("groups"), list) else []
        every = bool(groups) and len(groups) == _num(d.get("total_groups"))
        if n is None and tool == "series":
            ns = [_num(x.get("n_y")) for x in d.get("series") or [] if isinstance(x, dict)]
            n = sum(ns) if ns and None not in ns else None
        if n is None and tool == "groupby" and every:
            ns = [_num(g.get("n_y")) for g in groups]
            n = sum(ns) if None not in ns else \
                sum(_num(g.get("value")) or 0 for g in groups) if p.get("agg") == "count" else None
        if tool == "series" and _num(d.get("n")) is not None:
            of = _num(d["n"])
    elif tool == "groupby" and "profit" in (p.get("by") or []):
        groups = [g for g in d.get("groups") or [] if isinstance(g, dict)] if isinstance(d.get("groups"), list) else []
        i = p["by"].index("profit")
        if groups and len(groups) == _num(d.get("total_groups")):
            n = sum(_num(g.get("n")) or 0 for g in groups if isinstance(g.get("key"), list) and len(g["key"]) > i
                    and g["key"][i] is not None)
    elif tool == "series" and p.get("x") == "profit":
        n = _num(d.get("n"))
    if n is None or of is None:
        return None
    return {"n": int(n), "of": int(of)}


def _labelled_words(lab: dict | None) -> str | None:
    if not lab:
        return None
    return WORDS["labelled_text"].format(n=_exact(lab["n"]), of=_n(lab["of"], "row", "rows"),
                                         have="has" if lab["n"] == 1 else "have")


def _per_words() -> dict:
    """The per-deal / per-row switch's words, one shape in every answer: {deal, row, tip} (the label of the count an answer used is its words' `per_label`)."""
    return {"deal": WORDS["per"]["deal"], "row": WORDS["per"]["row"], "tip": WORDS["per_tip"]}


def _class_words() -> dict:
    from . import profile
    from .labels import CLASS_WORDS
    var = {p["id"]: p["var"] for p in profile.PARTS}
    var["calculated"] = var.get("observed")
    return {k: {"label": v.split(" — ")[0], "tip": v, "var": var.get(k, "--lb-none")} for k, v in CLASS_WORDS.items()}


NOTES = {
    "hist": {"clip": "Bins from the 1st to the 99th percentile; the rows outside are counted below and above.",
             "log": "Bins on a log10 scale; zero and below are counted apart (excluded).",
             "": "Every row of the scope is counted."},
    "scatter": "A random sample of the pairs where both values are present; the correlations cover the pairs drawn.",
    "corr": ("Pairwise complete rows, a cell blank below 30 pairs. With profit: among deals with an outcome — a biased "
             "subset, never a measure of what a feature is worth to P34."),
    "groupby": None,
    "series": "Integer steps are grouped exactly; others go into equal buckets.",
    "values": "Text values are cut to 80 characters.",
    "skew": ("SMD: the gap between the means in pooled standard deviations (above 0.25 is worth a look); PSI over 10 "
             "history-quantile bins (above 0.25: the shape moved)."),
    "outcome": ("Among deals with an outcome (a biased subset) — beside which deals have one: never a measure of what "
                "the feature is worth to P34."),
    "checks": None,
}
NOTE_BINNED = "{columns} {have} many values: grouped into 20 quantile bins."
NOTE_LEARNED = {"some": ("Against what P34 learns from: {menus} of the {sent} menus it is sent — the {late} still "
                         "within their write-off are left out until they settle."),
                "none": ("P34 learns from none of the {sent} menus it is sent yet — each is still within its "
                         "write-off: compare with “What P34 is sent” meanwhile.")}


def _learned_note(d: dict | None) -> str | None:
    """NOTE_LEARNED for a skew answer (its `learned` block) — None when the reference leaves nothing out."""
    lf = (d or {}).get("learned")
    if not isinstance(lf, dict) or not lf.get("menus_sent"):
        return None
    if not lf.get("menus"):
        return NOTE_LEARNED["none"].format(sent=f"{int(lf['menus_sent']):,}")
    late = int(lf.get("menus_sent") or 0) - int(lf.get("menus") or 0)
    if late <= 0:
        return None
    return NOTE_LEARNED["some"].format(menus=f"{int(lf['menus']):,}", sent=f"{int(lf['menus_sent']):,}",
                                       late=f"{late:,}")


def words_for(tool: str, p: dict, b: dict) -> dict:
    """An answer's words: the title and text (TOOLS, or the view's), the axes, the active filters in plain words, and — where outcomes show — the bias sentences."""
    t = next((x for x in TOOLS if x["id"] == tool), None)
    titles = {"describe": WORDS["features"]["title"], "feature": WORDS["feature"]["title"].format(column=p.get("x")),
              "rows": WORDS["rows"]["title"], "menus": WORDS["menus"]["title"], "lanes": WORDS["sales"]["title"],
              "item": WORDS["item"]["title"], "keys": WORDS["item"]["title"], "export": WORDS["export"]["download"]}
    n = NOTES.get(tool)
    if isinstance(n, dict):
        n = n["log" if p.get("log") else "clip" if p.get("clip") else ""]
    w: dict[str, Any] = {"title": t["label"] if t else titles.get(tool, tool), "text": t["text"] if t else None,
                         "note": n, "filters": _scope_words(p), "filters_none": WORDS["filters_none"],
                         "copy_api": WORDS["copy_api"], "copy_api_tip": WORDS["copy_api_tip"]}
    x, y = p.get("x"), p.get("y") if tool not in ("feature", "outcome") else None
    if tool == "hist":
        w["axis"] = {"x": (_axis_name(b, x) or "") + (" (log10)" if p.get("log") else ""), "y": "Rows"}
    elif tool == "scatter":
        w["axis"] = {"x": _axis_name(b, x), "y": _axis_name(b, y)}
    elif tool == "series":
        w["axis"] = {"x": _axis_name(b, x), "y": f"{AGG_WORDS.get(p.get('agg'), p.get('agg'))} of {y}" if y else "Rows"}
    elif tool == "groupby":
        w["axis"] = {"x": " × ".join(p.get("by") or []),
                     "y": f"{AGG_WORDS.get(p.get('agg'), p.get('agg'))} of {y}" if y else "Rows"}
    elif tool == "values":
        w["axis"] = {"x": x, "y": "Rows"}
    elif tool in ("feature", "outcome"):
        w["axis"] = {"x": _axis_name(b, x), "y": "Rows"}
    if tool in ("feature", "outcome", "corr", "menus", "lanes", "describe", "checks", "item", "skew"):
        w.update(_bias())
        if p.get("per"):
            w["per"] = _per_words()
            w["per_label"] = WORDS["per"][p["per"]]
            w["per_tip"] = WORDS["per_tip"]
    elif tool in ("hist", "scatter", "groupby", "series", "values", "rows") and _on_outcomes(tool, p):
        w.update({k: v for k, v in _bias().items() if k in ("bias", "biased")})
    if tool in ("feature", "outcome", "menus", "lanes") or (tool == "hist" and p.get("by") == "class") or \
            (tool == "scatter" and p.get("color") == "class"):
        w["classes"] = _class_words()
    if tool in ("feature", "outcome"):
        w.update({k: WORDS["feature"][k] for k in ("hist", "hist_tip", "share", "share_tip", "drift", "drift_tip",
                                                  "outcome", "outcome_tip", "selection", "selection_tip",
                                                  "labelled_vs_none", "labelled_vs_none_tip", "by_class",
                                                  "by_class_tip", "log", "log_tip", "outcome_reasons")})
    return w


def _state_fields(got: dict, b: dict, sp: dict, route: str, rename: dict | None = None) -> dict:
    api = api_of(b["id"], route, sp["params"], rename)
    out: dict[str, Any] = {"tool": sp["tool"], "api": api, "curl": curl_of(api)}
    kind = got["kind"]
    if kind in ("ready", "stale"):
        e = got["entry"]
        out.update(state="ready", data_as_of=e.as_of, seed=sp["params"].get("seed"), stale=kind == "stale")
        if kind == "stale":
            out.update(as_of=e.at, refreshing=bool(got.get("refreshing")),
                       stale_words=(WORDS["stale_refreshing"] if got.get("refreshing") else WORDS["stale"])
                       .format(at=_clock(e.at)))
            if got.get("refreshing"):
                out["retry_ms"] = RETRY_MS
    elif kind == "job":
        job = got["job"]
        out.update(state="running" if job.state == "running" else "queued", started_at=job.started_at or job.created,
                   message=job.message, retry_ms=RETRY_MS)
        if job.admission:
            out["admission"] = job.admission
    elif kind == "busy":
        out.update(state="busy", message=WORDS["busy"], retry_ms=RETRY_MS)
    else:
        out.update(state="error", error=got.get("error"), message=got.get("message"))
        if got.get("admission"):
            out["admission"] = got["admission"]
    return out


def _fields(got: dict) -> dict | None:
    """The tool's own fields of a ready (or stale) answer, parsed — for the routes that add to them."""
    if got["kind"] in ("ready", "stale"):
        return json.loads(got["entry"].body)
    return None


def _splice(body: bytes, extra: dict) -> bytes:
    """The tool's bytes with `extra` merged in, never parsed: `extra`'s keys after the tool's (they win)."""
    tail = _dumps(_clean(extra))
    if body.strip() in (b"{}", b""):
        return tail
    return body.rstrip()[:-1] + b"," + tail[1:]


DROP = object()


def _counted_body(d: dict | None, replace: dict | None) -> bytes | None:
    if not replace or not isinstance(d, dict):
        return None
    out = {k: v for k, v in d.items() if replace.get(k, k) is not DROP}
    out.update({k: v for k, v in replace.items() if v is not DROP})
    return _dumps(_clean(out))


def respond(got: dict, b: dict, sp: dict, route: str, words: dict, *, rename: dict | None = None,
            add: dict | None = None, body: bytes | None = None) -> Response:
    """A job-backed answer: the state's fields and the words, merged into the tool's bytes when ready (`add`: more fields of the route)."""
    extra = {**_state_fields(got, b, sp, route, rename), "words": words, **(add or {})}
    if got["kind"] in ("ready", "stale"):
        body = got["entry"].body if body is None else body
        for k in ("tool", "seed"):
            if f'"{k}":'.encode() in body:
                extra.pop(k, None)
        return Response(_splice(body, extra), media_type="application/json")
    return _json(extra)


def _wait_s(q: dict) -> float:
    v = _num(q.get("wait"))
    return float(WAIT_DEFAULT) if v is None else max(0.0, min(float(WAIT_MAX), v))


async def run(b: dict, sp: dict, sch: dict, q: dict, *, instant: bool = False) -> dict:
    """Ask for the job, wait up to `wait` s for it (asyncio), then its answer (`ask`'s kinds)."""
    try:
        got = await asyncio.to_thread(ask, b, sp, sch, fresh=_bool(q.get("fresh")))
    except HTTPException as e:
        if not instant or e.status_code != 409:
            raise
        return {"kind": "error", "error": "archived", "message": e.detail}
    if got["kind"] == "job":
        await _wait(got["job"], _wait_s(q))
    return _after(got)


async def _prepare(bid: str, request: Request) -> tuple[dict, dict, dict]:
    """(the business, the query, the tables' schemas) — read in a thread (a first schema read opens the files)."""
    b = await asyncio.to_thread(_biz, bid)
    q = _query(request)
    sch = await asyncio.to_thread(_schemas, b)
    if sch is None:
        raise HTTPException(409, WORDS["unreadable"])
    return b, q, sch



_O_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
_O_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)


def _regular(p: str | pathlib.Path) -> bool:
    """`p` is not a pipe, socket or device (lstat; absent counts as regular — its reader says so)."""
    try:
        return stat.S_ISREG(os.lstat(p).st_mode)
    except OSError:
        return True


def _open_regular(path: str | pathlib.Path) -> io.BufferedReader:
    """A regular file opened O_NOFOLLOW | O_NONBLOCK as a binary file object — OSError for anything else."""
    fd = os.open(str(path), _O_FILE)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise IsADirectoryError(str(path))
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


class Refused(Exception):
    """A path the view does not open: (status, words)."""

    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status, self.text = status, text


def _open_dir(root: str, parts: list[str]) -> int:
    fd = os.open(root, _O_DIR)
    try:
        for part in parts:
            nfd = os.open(part, _O_DIR, dir_fd=fd)
            os.close(fd)
            fd = nfd
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_file(root: str, parts: list[str], name: str) -> int:
    """A regular file's fd under `root`/`parts` (dir_fd chain, O_NOFOLLOW) — OSError otherwise."""
    dfd = _open_dir(root, parts)
    try:
        fd = os.open(name, _O_FILE, dir_fd=dfd)
    finally:
        os.close(dfd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise IsADirectoryError(name)
    return fd


def _read_text(b: dict, rel: str, cap: int = SOURCE_MAX) -> dict | None:
    """{text, bytes, modified, truncated} of a text file of the business folder (≤ `cap` bytes kept), or None when it is absent, a link, not a regular file or not text (a NUL byte)."""
    parts = [x for x in rel.split("/") if x]
    try:
        fd = _open_file(_root(b), parts[:-1], parts[-1])
    except (OSError, ValueError):
        return None
    try:
        st = os.fstat(fd)
        data = os.pread(fd, cap + 1, 0)
    except OSError:
        return None
    finally:
        os.close(fd)
    if b"\x00" in data:
        return None
    return {"text": data[:cap].decode("utf-8", "replace"), "bytes": st.st_size, "modified": st.st_mtime,
            "truncated": len(data) > cap}


def _stream(fd: int, size: int):
    try:
        sent = 0
        while sent < size:
            chunk = os.pread(fd, min(CHUNK, size - sent), sent)
            if not chunk:
                break
            sent += len(chunk)
            yield chunk
    finally:
        os.close(fd)


def _disposition(name: str) -> str:
    """An attachment's header: an ASCII fallback (no quote, backslash or control character) and the UTF-8 name."""
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in name) or "download"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(name, safe='')}"



_meanings_cache: "collections.OrderedDict[str, tuple]" = collections.OrderedDict()
MEANINGS_KEPT = 32
MEANING_MAX = 600
MENTION_MAX = 300
_BULLET = re.compile(r"^\s{0,3}(?:[-*+]|\d{1,3}[.)])\s+")
_SEPROW = re.compile(r"^\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
_U = r"(?:\((?P<u>[^()\n]{0,80})\)\s*)?"
_DEFS = (
    re.compile(r"^`(?P<n>[^`\n]{1,80})`\s*" + _U + r"(?:—|–|:|=|-{1,2})\s*(?P<t>.+)$", re.S),
    re.compile(r"^\*\*(?P<n>[^*\n]{1,80}?)[:—–]\s*\*\*\s*(?P<t>.+)$", re.S),
    re.compile(r"^\*\*`?(?P<n>[^*`\n]{1,80}?)`?\*\*\s*" + _U + r"(?:—|–|:)\s*(?P<t>.+)$", re.S),
    re.compile(r"^(?P<n>[A-Za-z_][\w.\-*]{0,80})\s*" + _U + r"(?:\s*[—–:]|\s+-{1,2})\s+(?P<t>.+)$", re.S),
)
_SPLIT = re.compile(r";\s+(?=`[^`\n]{1,80}`\s*(?:\([^()\n]{0,80}\)\s*)?(?:—|–|:|=|-))")
_TICKED = re.compile(r"`([^`\n]{1,80})`")
_NAME_OK = re.compile(r"^[^\s`|]+$")
_NAME_CELLS = ("column", "name", "field", "feature", "col", "variable")
_DICT_HEAD = re.compile(r"^(#{1,3})[ \t]+data dictionary\b[^\n]*$", re.M | re.I)
_HEADING = re.compile(r"^(#{1,6})[ \t]", re.M)


def _clip_text(text: str, n: int) -> str:
    t = text.strip().rstrip(" ;,")
    if len(t) > n:
        t = t[:n].rstrip(" ;,") + "…"
    if t.count("`") % 2:
        i = t.rfind("`")
        t = t[:i] + t[i + 1:]
    return t


def _items(text: str) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    cur: list[str] | None = None
    bullet = False
    table: list[str] = []

    def item(parts: list[str]) -> tuple[str, str]:
        return ("item", " ".join(" ".join(parts).split()))

    def flush() -> None:
        nonlocal cur, table
        if cur is not None:
            out.append(item(cur))
            cur = None
        if table:
            out.append(("table", list(table)))
            table = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            flush()
            continue
        if s.startswith("|"):
            if cur is not None:
                out.append(item(cur))
                cur = None
            table.append(" ".join(s.split()))
            continue
        if table:
            flush()
        m = _BULLET.match(line)
        if m:
            flush()
            cur, bullet = [line[m.end():].strip()], True
        elif cur is not None and (line[:1].isspace() or bullet):
            cur.append(s)
        else:
            flush()
            cur, bullet = [s], False
    flush()
    return out


def _cells(row: str) -> list[str]:
    s = row.strip()
    s = s[1:] if s.startswith("|") else s
    s = s[:-1] if s.endswith("|") else s
    return [c.strip() for c in re.split(r"(?<!\\)\|", s)]


def _bare(name: str) -> str | None:
    """A defined name as a column name: its backticks and stars gone; None when it cannot be one."""
    n = name.strip().strip("`*").strip()
    return n if n and _NAME_OK.match(n) else None


def parse_dictionary(text: str) -> dict:
    defs: dict[str, str] = {}
    globs: list[tuple[str, str]] = []
    mentions: dict[str, str] = {}

    def define(name: str, body: str, unit: str | None = None) -> str | None:
        n = _bare(name)
        body = " ".join(str(body).split()).rstrip(" ;,")
        if not n or not body:
            return None
        body = _clip_text(f"{body} ({unit.strip()})" if unit and unit.strip() else body, MEANING_MAX)
        if "*" in n or "?" in n:
            globs.append((n, body))
        else:
            defs.setdefault(n, body)
        return n

    for kind, val in _items(text):
        if kind == "table":
            rows = [_cells(r) for r in val]
            head, start = None, 0
            if len(rows) > 1 and _SEPROW.match(val[1]):
                head, start = [c.lower().strip("`* ") for c in rows[0]], 2
            ni = next((i for i, h in enumerate(head or []) if h in _NAME_CELLS), 0)
            skip = {i for i, h in enumerate(head or []) if h == "table"}
            for cells in rows[start:]:
                if len(cells) <= ni or _SEPROW.match("|".join(cells)):
                    continue
                rest = [c for i, c in enumerate(cells) if i != ni and i not in skip and c and c not in ("—", "-")]
                n = define(cells[ni], " · ".join(rest))
                line = " · ".join(c for c in cells if c)
                for t in _TICKED.findall(line):
                    if _bare(t) and _bare(t) != n:
                        mentions.setdefault(_bare(t), _clip_text(line, MENTION_MAX))
            continue
        named: set[str] = set()
        for part in _SPLIT.split(val):
            part = part[:4 * MEANING_MAX]
            for rx in _DEFS:
                m = rx.match(part)
                if m:
                    n = define(m.group("n"), m.group("t"), m.groupdict().get("u"))
                    if n:
                        named.add(n)
                    break
        for t in _TICKED.findall(val):
            n = _bare(t)
            if n and n not in named:
                mentions.setdefault(n, _clip_text(" ".join(val.split()), MENTION_MAX))
    return {"defs": defs, "globs": globs, "mentions": mentions}


def _dictionary_sections(text: str) -> tuple[list[str], str]:
    sections: list[str] = []
    rest: list[str] = []
    pos = 0
    for m in _DICT_HEAD.finditer(text):
        if m.start() < pos:
            continue
        level = len(m.group(1))
        end = len(text)
        for h in _HEADING.finditer(text, m.end()):
            if len(h.group(1)) <= level:
                end = h.start()
                break
        rest.append(text[pos:m.start()])
        sections.append(text[m.start():end])
        pos = end
    rest.append(text[pos:])
    return sections, "".join(rest)


def _merged(parsed: list[dict]) -> dict:
    """Several parsed sections of one source as one: a later section's definition (or mention) of a name wins over an earlier one's, and its globs come first."""
    out: dict = {"defs": {}, "globs": [], "mentions": {}}
    for d in parsed:
        out["defs"].update(d["defs"])
        out["mentions"].update(d["mentions"])
    out["globs"] = [g for d in reversed(parsed) for g in d["globs"]]
    return out


def _pack_rel(b: dict) -> str | None:
    """The installed data pack's dictionary, relative to the folder (pack_install.current), or None."""
    try:
        from . import pack_install
        cur = pack_install.current(b)
    except Exception:
        return None
    return f"{cur['dir']}/DATA_DICTIONARY.md" if cur and cur.get("dir") else None


def _source_texts(b: dict) -> dict[str, dict | None]:
    """{id: {text, bytes, modified, truncated} | None} of every meaning source (SOURCE_IDS) — read safely, never masked here (meanings() and source() mask what they show)."""
    from . import column_notes, descriptions
    desc = b.get("description") or ""
    row = descriptions.current(b["id"])
    acc = (row or {}).get("text") or ""
    pack = _pack_rel(b)
    out = {"description": {"text": desc, "bytes": len(desc.encode()), "modified": None, "truncated": False}
           if desc.strip() else None,
           "p34": {"text": acc, "bytes": len(acc.encode()), "modified": (row or {}).get("created_at"),
                   "truncated": False} if acc.strip() else None,
           "features": _read_text(b, "research/features.md"),
           "schema": _read_text(b, "publish/schema.md"),
           "labels": _read_text(b, "research/LABELS.md"),
           "pack": _read_text(b, pack) if pack else None,
           "notes": _read_text(b, column_notes.FILE, column_notes.MAX_BYTES) if column_notes.enabled() else None}
    return {k: v if v and v["text"].strip() else None for k, v in out.items()}


def _sources_sig(b: dict) -> tuple:
    from . import column_notes, descriptions
    row = descriptions.current(b["id"]) or {}
    root = _root(b)
    sig = []
    for rel in ("research/features.md", "publish/schema.md", "research/LABELS.md", _pack_rel(b),
                column_notes.FILE if column_notes.enabled() else None):
        try:
            st = os.lstat(os.path.join(root, rel)) if rel else None
            sig.append((rel, st.st_mtime_ns, st.st_size) if st else None)
        except OSError:
            sig.append(None)
    return (_hash(b.get("description")), row.get("seq"), _hash(row.get("text")), tuple(sig))


def _noted(text: str, vals: list[str]) -> dict:
    """The robot's column notes as a parsed source: a meaning per column, masked — together (a sheet can hold thousands), each by itself should the lines not match any more."""
    from . import column_notes
    said = {c: n["meaning"] for c, n in column_notes.of(column_notes.parse(text.encode())[0]).items() if "meaning" in n}
    shown = _mask("\n".join(said.values()), vals).split("\n")
    if len(shown) != len(said):
        shown = [_mask(t, vals) for t in said.values()]
    return {"defs": {c: _clip_text(t, MEANING_MAX) for c, t in zip(said, shown)}, "globs": [], "mentions": {}}


def meanings(b: dict) -> dict:
    sig = _sources_sig(b)
    with _lock:
        hit = _meanings_cache.get(b["id"])
        if hit and hit[0] == sig:
            return hit[1]
    from . import secretscan
    vals = secretscan.own_values()
    texts = _source_texts(b)
    labels = WORDS["meanings"]["sources"]
    sections, rest = _dictionary_sections((texts.get("description") or {}).get("text") or "")
    acc = (texts.get("p34") or {}).get("text") or ""
    order = [("description", labels["description"][0], sections),
             ("p34", labels["p34"][0], _dictionary_sections(acc)[0] or [acc]),
             ("schema", labels["schema"][0], [(texts.get("schema") or {}).get("text") or ""]),
             ("features", labels["features"][0], [(texts.get("features") or {}).get("text") or ""]),
             ("pack", labels["pack"][0], [(texts.get("pack") or {}).get("text") or ""]),
             ("description", WORDS["meanings"]["rest"], [rest])]
    noted = _noted(texts["notes"]["text"], vals) if texts.get("notes") else {"defs": {}}
    out = {"sources": [*([("notes", labels["notes"][0], noted)] if noted["defs"] else []),
                       *((sid, label, _merged([parse_dictionary(_mask(t, vals)) for t in parts if t.strip()]))
                         for sid, label, parts in order if any(t.strip() for t in parts))],
           "found": {k: v is not None for k, v in texts.items()}}
    with _lock:
        _meanings_cache[b["id"]] = (sig, out)
        _meanings_cache.move_to_end(b["id"])
        while len(_meanings_cache) > MEANINGS_KEPT:
            _meanings_cache.popitem(last=False)
    return out


def meaning(m: dict, name: str, table: str = "menus") -> dict:
    """One column's meaning: {text, source, source_label, kind} — a definition (by the sources' priority), else a glob's, else the contract's own, else a mention, else none."""
    for sid, label, parsed in m["sources"]:
        if name in parsed["defs"]:
            return {"text": parsed["defs"][name], "source": sid, "source_label": label, "kind": "defined"}
    for sid, label, parsed in m["sources"]:
        for pat, text in parsed["globs"]:
            if fnmatch.fnmatchcase(name, pat):
                return {"text": text, "source": sid, "source_label": label, "kind": "defined"}
    if name in CONTRACT_MEANINGS or (table == "sales" and name == "T"):
        text = SALES_T if table == "sales" and name == "T" else CONTRACT_MEANINGS[name]
        return {"text": text, "source": "contract", "source_label": WORDS["meanings"]["contract"], "kind": "contract"}
    for sid, label, parsed in m["sources"]:
        if name in parsed["mentions"]:
            return {"text": parsed["mentions"][name], "source": sid, "source_label": label, "kind": "mentioned"}
    return {"text": None, "source": None, "source_label": WORDS["meanings"]["none"], "kind": "none"}


def meaning_sources(b: dict, m: dict) -> list[dict]:
    from . import column_notes
    out = []
    for sid in SOURCE_IDS:
        if sid == "notes" and not column_notes.enabled():
            continue
        label, path, tip = WORDS["meanings"]["sources"][sid]
        if sid == "pack":
            path = _pack_rel(b) or path
        found = bool(m["found"].get(sid))
        out.append({"id": sid, "label": label, "path": path, "found": found,
                    "tip": tip if found else f"{tip} — {WORDS['meanings']['missing']}",
                    "view_api": f"api/businesses/{b['id']}/analyst/source?id={sid}" if found else None,
                    "view": WORDS["meanings"]["view"], "view_tip": WORDS["meanings"]["view_tip"]})
    return out



def _status(b: dict) -> str:
    st = b.get("status") or ""
    if not b.get("started") and st != "archived":
        return WORDS["status"]["not_started"]
    return WORDS["status"].get(st, st)


def business_view(b: dict) -> dict:
    from . import markets, money
    p = _params(b)
    return {"id": b["id"], "name": b["name"], "market": (markets.get(b["market_id"]) or {}).get("name", b["market_id"]),
            "market_id": b["market_id"], "t_unit": p.get("t_unit") or None, "horizon": p.get("horizon") or None,
            "currency": money._cur(b), "status": b.get("status"), "status_label": _status(b),
            "started": bool(b.get("started")), "archived": b.get("status") == "archived"}


def tables_view(b: dict, sch: dict | None) -> list[dict]:
    links = _links(b)
    paths = _paths(b)
    feats = _features(sch)
    out = []
    for n in p34.TABLES:
        w = WORDS["tables"][n]
        t = (sch or {}).get(n)
        if t is None:
            text = (WORDS["table_link"].format(file=links[n]) if n in links else
                    WORDS["table_unreadable"] if sch is None and paths.get(n) else
                    WORDS["table_missing"].format(name=n))
            out.append({"name": n, "label": w["label"], "tip": w["tip"], "present": False, "text": text})
            continue
        p, fo = t["path"], t["footer"]
        try:
            st = p.stat()
        except OSError:
            st = None
        nf = len(feats) if n == "menus" else len([c for c in t["columns"] if c in set(feats)]) if n == "current_menu" \
            else None
        out.append({
            "name": n, "label": w["label"], "tip": w["tip"], "present": True, "file": f"data/{p.name}",
            "format": t["format"], "rows": t.get("rows"), "rows_text": _exact(t["rows"]) if t.get("rows") is not None
            else "—", "columns": len(t["columns"]), "features": nf, "bytes": t.get("bytes"),
            "bytes_text": _size(t.get("bytes")), "modified": st.st_mtime if st else None,
            "modified_text": _ago(st.st_mtime) if st else "", "row_groups": fo["row_groups"] if fo else None,
            "download": {"url": f"api/businesses/{b['id']}/analyst/download/{n}", "label": WORDS["download"]["label"],
                         "tip": WORDS["download"]["tip"].format(size=_size(t.get("bytes")))},
            "export": {"csv_api": api_of(b["id"], "export", {"table": n, "rows": "all", "format": "csv"}),
                       "parquet_api": api_of(b["id"], "export", {"table": n, "rows": "all", "format": "parquet"}),
                       "label": WORDS["export_table"]["label"], "csv": WORDS["export_table"]["csv"],
                       "parquet": WORDS["export_table"]["parquet"], "tip": WORDS["export_table"]["tip"]}})
    return out


def _plain(v: Any) -> str:
    f = _num(v)
    if f is None:
        return _md(v) if v not in (None, "") else "—"
    if f == 0:
        return "0"
    if f.is_integer() and abs(f) < 1e15:
        return str(int(f))
    return repr(f)


def _described(b: dict, sch: dict) -> dict:
    try:
        d = _peek(b, spec(b, "describe", {"table": "menus", "rows": "history"}, sch), sch)
    except HTTPException:
        return {}
    if not isinstance(d, dict):
        return {}
    idx = _stats_index(d)
    out: dict[str, Any] = {}
    if _num(d.get("rows_matched")) is not None:
        out["rows"] = int(d["rows_matched"])
    for name, k in (("key", "keys"), ("menu", "menus")):
        e = idx.get(name) or {}
        if _num(e.get("distinct")) is not None and not e.get("distinct_capped"):
            out[k] = int(e["distinct"])
    e = idx.get("profit") or {}
    if _num(e.get("count")) is not None:
        out["labelled"] = int(e["count"]) + int(_num(e.get("infinite")) or 0)
    e = idx.get("T") or {}
    if _num(e.get("min")) is not None and _num(e.get("max")) is not None:
        out["T"] = (_num(e["min"]), _num(e["max"]))
    return out



def _block(b: dict) -> dict:
    """The `unsettled` block of the business's profiled history (profile.block: {horizon (None: nothing unsettled), t_hours, anchor, learned, words}) — never raises."""
    from . import profile
    return profile.block(b["id"], b)


def _marked(items: Any, blk: dict | None, bid: str | None = None) -> None:
    """Each menu (or T) of `items` (dicts with a T) gets its mark in place — {unsettled, settles_at, until, counted, past} — only when the block declares a horizon (otherwise nothing changes)."""
    if not (blk or {}).get("horizon") or not isinstance(items, list):
        return
    from . import profile
    its = [m for m in items if isinstance(m, dict) and "T" in m]
    ts = [m.get("T") for m in its]
    try:
        if bid and any(t is None for t in ts):
            inf = {str(r["menu"]): r["t_inf"] for r in db.q(
                "SELECT menu, t_inf FROM history_profile WHERE business_id=? AND t_inf IN (1, -1)", (bid,))}
            ts = [float("inf") * inf[str(m.get("menu"))] if t is None and str(m.get("menu")) in inf else t
                  for m, t in zip(its, ts)]
    except Exception:
        pass
    for m, mk in zip(its, profile.marks(ts, blk) if its else []):
        m.update(mk)


def _until(blk: dict | None, T: Any = None, bid: str | None = None) -> str:
    try:
        from . import profile, unsettled
        w = unsettled.earliest_until([T], blk) if T is not None else ""
        if not w and bid:
            w = profile.until_first(bid, blk)
        return w or ""
    except Exception:
        return ""


def _out(until: str, n: Any = 2) -> str:
    from . import unsettled
    return unsettled.out_until(until, n)


def _stays(until: str) -> str:
    from . import unsettled
    return until or unsettled.WORDS["until_one"]


def _inventory(b: dict, t: dict, blk: dict | None) -> dict | None:
    if not (blk or {}).get("horizon") or not t:
        return None
    try:
        from . import profile
        sp = profile.split_totals(t, blk)
        if not sp.get("known") or not isinstance(sp.get("unsettled"), dict):
            return None
        out: dict[str, Any] = {k: sp["unsettled"].get(k) for k in ("rows", "menus", "labelled", "deals", "groups")}
    except Exception:
        return None
    out["until"] = _until(blk, bid=b["id"])
    out["learned"] = bool((blk or {}).get("learned"))
    return out


def _inv_words(inv: dict | None, key: str, total: Any, *, menus: bool = False) -> str:
    if not inv:
        return ""
    u = inv.get(key)
    if not isinstance(u, (int, float)) or isinstance(u, bool) or u <= 0:
        return ""
    if isinstance(total, (int, float)) and not isinstance(total, bool) and u > total:
        return ""
    learned = inv.get("learned")
    w = UNSETTLED_WORDS[("inv_menus" if menus else "inv_part") + ("_learned" if learned else "")]
    until = inv.get("until") or ""
    return w.format(u=_exact(u), until=_stays(until) if learned else _out(until, u if menus else 2))


def _with(sub: str, more: str) -> str:
    return f"{sub} · {more}" if sub and more else sub or more


def _unsettled_note(b: dict, blk: dict | None, measured: dict, t: dict) -> str | None:
    """The overview's note on unsettled menus (UNSETTLED_WORDS note) — None without a horizon or an unsettled menu."""
    inv = _inventory(b, t, blk)
    if not inv or not inv.get("menus"):
        return None
    total = _first((measured.get("history") or {}).get("menus"), (t or {}).get("menus"))
    if not total or inv["menus"] > total:
        return None
    learned = inv.get("learned")
    w = UNSETTLED_WORDS["note_learned" if learned else "note"]
    return w.format(u=_exact(inv["menus"]), total=_exact(total), h=_plain(blk["horizon"]),
                    until=_stays(inv["until"]) if learned else _out(inv["until"], inv["menus"]))


def _menus_counted(stats: dict | None, prof: dict | None, blk: dict | None) -> tuple[dict, str] | None:
    if not (blk or {}).get("horizon") or (blk or {}).get("learned"):
        return None
    from . import unsettled
    M = (stats or {}).get("menus") if isinstance((stats or {}).get("menus"), list) else []
    P = (prof or {}).get("points") if isinstance((prof or {}).get("points"), list) else []
    n = of = u = 0
    late = False
    if M:
        per = "row" if (stats or {}).get("per") == "row" else "deal"
        for m in M:
            lab, tot = int(m.get("labelled") or 0), int(m.get("rows" if per == "row" else "keys") or 0)
            if m.get("counted") is False:
                late, u = True, u + lab
            else:
                n, of = n + lab, of + tot
    elif P:
        deals = all(isinstance(m.get("deals"), dict) for m in P)
        per = "deal" if deals else "row"
        for m in P:
            if deals:
                tot = sum(int(v or 0) for v in m["deals"].values())
                lab = tot - int(m["deals"].get("none") or 0)
            else:
                tot = int(m.get("rows") or 0)
                lab = sum(int(m.get(c) or 0) for c in ("observed", "calculated", "speculated", "ours", "unstated"))
            if m.get("counted") is False:
                late, u = True, u + lab
            else:
                n, of = n + lab, of + tot
    else:
        return None
    if not late:
        return None
    text = UNSETTLED_WORDS["menus_counted"].format(of=_exact(of), unit=UNSETTLED_WORDS["units"][per],
                                                   n=unsettled.count_words(n, u))
    return {"n": n, "of": of, "unsettled": u, "per": per}, text


def _split_known(part: Any, blk: dict | None) -> bool:
    """Whether a split answer (the engine's outcome or labels part, analyst_child) was split by the block's h."""
    u = part.get("unsettled") if isinstance(part, dict) else None
    return isinstance(u, dict) and bool((blk or {}).get("horizon")) and u.get("h") == (blk or {}).get("horizon")


def _split_state(part: Any, blk: dict | None) -> str | None:
    if not (blk or {}).get("horizon"):
        return None
    if (blk or {}).get("learned"):
        return "learned"
    return "settled" if _split_known(part, blk) else "pending"


def _counted_items(items: Any, state: str | None, known: bool = True) -> list:
    out = []
    for x in items if isinstance(items, list) else []:
        if not isinstance(x, dict):
            out.append(x)
            continue
        e = {k: v for k, v in x.items() if k != "settled" and (known or k != "unsettled")}
        if state == "settled" and isinstance(x.get("settled"), dict):
            e.update(x["settled"])
        out.append(e)
    return out


def _counted(part: dict, blk: dict | None, state: str, items: str, keys: tuple) -> dict:
    known = _split_known(part, blk)
    out = dict(part)
    if not known:
        out.pop("settled", None)
        out.pop("unsettled", None)
    elif state == "settled" and isinstance(part.get("settled"), dict):
        out.update({k: part["settled"].get(k) for k in keys})
    out[items] = _counted_items(part.get(items), state, known)
    out["counted"] = {"settled": "settled", "learned": "all"}.get(state, "pending")
    return out


def _outcome_counted(o: Any, blk: dict | None) -> tuple[Any, str | None]:
    """(the outcome view as the page counts it, its state — _split_state)."""
    state = _split_state(o, blk)
    if state is None or not isinstance(o, dict):
        return o, state
    try:
        return _counted(o, blk, state, "bins", ("deals", "n", "pearson", "spearman")), state
    except Exception:
        return o, None


def _labels_counted(lab: Any, blk: dict | None) -> tuple[Any, str | None]:
    state = _split_state(lab, blk)
    if state is None or not isinstance(lab, dict):
        return lab, state
    try:
        return _counted(lab, blk, state, "lanes", ("units",)), state
    except Exception:
        return lab, None


def _per_of(part: Any) -> str:
    return "row" if isinstance(part, dict) and part.get("per") == "row" else "deal"


def _units(n: Any, per: str) -> str:
    return _n(n, "row", "rows") if per == "row" else _n(n, "deal", "deals")


def _lanes_note(b: dict, blk: dict | None, labels: Any, state: str | None) -> str | None:
    if not state or not isinstance(labels, dict):
        return None
    try:
        if state == "pending":
            return UNSETTLED_WORDS["lanes_pending"]
        u = labels.get("unsettled") if isinstance(labels.get("unsettled"), dict) else {}
        if not u.get("units"):
            return None
        per = _per_of(labels)
        if state == "learned":
            return UNSETTLED_WORDS["lanes_learned"].format(u=_units(u["units"], per), l=_exact(u.get("labelled")),
                                                           until=_stays(_until(blk, u.get("first_T"), b["id"])))
        from . import unsettled
        s = labels.get("settled") if isinstance(labels.get("settled"), dict) else {}
        return UNSETTLED_WORDS["lanes"].format(unit_cap=UNSETTLED_WORDS["units_cap"][per],
                                               n=unsettled.count_words(s.get("units"), u["units"]),
                                               l=unsettled.count_words(s.get("labelled"), u.get("labelled")),
                                               until=_out(_until(blk, u.get("first_T"), b["id"])))
    except Exception:
        return None


def _lane_column(b: dict, blk: dict | None, labels: Any, state: str | None) -> dict | None:
    """The outcome lanes table's column of each lane's unsettled part ({label, tip}) — its deals (rows) in unsettled menus, beside figures that leave them out (or, learned, count them)."""
    if state not in ("settled", "learned") or not isinstance(labels, dict):
        return None
    try:
        u = labels.get("unsettled") if isinstance(labels.get("unsettled"), dict) else {}
        if not u.get("units"):
            return None
        cap = UNSETTLED_WORDS["units_cap"][_per_of(labels)]
        until = _until(blk, u.get("first_T"), b["id"])
        tip = (UNSETTLED_WORDS["lane_column_tip_learned"].format(unit_cap=cap, until=_stays(until))
               if state == "learned" else UNSETTLED_WORDS["lane_column_tip"].format(unit_cap=cap, until=_out(until)))
        return {"label": UNSETTLED_WORDS["lane_column"], "tip": tip}
    except Exception:
        return None


def _bin_words(o: Any, state: str | None) -> list | None:
    if state not in ("settled", "learned") or not isinstance(o, dict):
        return None
    try:
        per = _per_of(o)
        key = "bin_part_learned" if state == "learned" else "bin_part"
        out = []
        for x in o.get("bins") or []:
            u = x.get("unsettled") if isinstance(x, dict) else None
            out.append(UNSETTLED_WORDS[key].format(u=_units(u["deals"], per), l=_exact(u.get("n")))
                       if isinstance(u, dict) and u.get("deals") else None)
        return out if any(out) else None
    except Exception:
        return None


def _late_ts(bid: str, h: Any) -> list[float]:
    """The profiled menus' unsettled T, oldest first (history_profile keeps the newest menus, so the unsettled ones are there) — one indexed read, SQL only; [] when it cannot be read."""
    try:
        return sorted(float(r["T"]) for r in db.q("SELECT DISTINCT T FROM history_profile WHERE business_id=? AND "
                                                    "T > ? AND T != 0", (bid, -float(h))) if _num(r.get("T")) is not None)
    except Exception:
        return []


def _bin_marks(bins: Any, blk: dict | None, bid: str) -> list[dict] | None:
    h = (blk or {}).get("horizon")
    if not h or not isinstance(bins, list):
        return None
    from . import profile, unsettled
    late = _late_ts(bid, h)
    found = []
    edges = [(i, _num(x.get("lo")), _num(x.get("hi"))) for i, x in enumerate(bins) if isinstance(x, dict)]
    edges = [(i, lo, hi) for i, lo, hi in edges if lo is not None and hi is not None]
    try:
        wholes = [bool(w) for w in unsettled.mask([lo for _, lo, _ in edges], h)] if edges else []
    except Exception:
        wholes = [unsettled.is_unsettled(lo, h) for _, lo, _ in edges]
    for (i, lo, hi), whole in zip(edges, wholes):
        last = i == len(bins) - 1
        inside = [t for t in late if lo <= t and (t <= hi if last else t < hi)]
        if whole or inside:
            found.append((i, whole, inside[0] if inside else None))
    dated = [t for _, _, t in found if t is not None]
    words = iter(m["until"] for m in profile.marks(dated, blk)) if dated else iter(())
    out = [{"i": i, "unsettled": True, "partial": not whole, "until": next(words) if t is not None else ""}
           for i, whole, t in found]
    return out or None


def _series_marks(series: Any, blk: dict | None, bid: str) -> list[dict] | None:
    h = (blk or {}).get("horizon")
    if not h or not isinstance(series, dict) or not isinstance(series.get("t"), list) or not series["t"]:
        return None
    try:
        from . import profile, unsettled
        T = [_num(v) for v in series["t"]]
        if series.get("exact"):
            late = unsettled.mask(T, h)
            idx = [i for i in range(len(T)) if late[i]]
            out = [{"i": i, "unsettled": True, "partial": False, "until": m["until"]}
                   for i, m in zip(idx, profile.marks([T[i] for i in idx], blk) if idx else [])]
            return out or None
        if any(v is None for v in T):
            return None
        w = (T[1] - T[0]) if len(T) > 1 else 1.0
        if not w > 0:
            return None
        tol, edge = abs(w) * 1e-6, -float(h)

        def snap(v: float) -> float:
            return edge if abs(v - edge) <= tol else v
        return _bin_marks([{"lo": snap(c - w / 2), "hi": snap(c + w / 2)} for c in T], blk, bid)
    except Exception:
        return None


def _panel_note(b: dict, blk: dict | None, table: str, column: str, params: dict | None = None,
                outcome: Any = None, state: str | None = None) -> str | None:
    p = params if isinstance(params, dict) else {}
    if not state or not (blk or {}).get("horizon") or table != "menus" or p.get("rows") == "task" \
            or not isinstance(outcome, dict):
        return None
    try:
        h = _plain(blk["horizon"])
        if state == "pending":
            return UNSETTLED_WORDS["panel_pending"].format(h=h)
        u = outcome.get("unsettled") if isinstance(outcome.get("unsettled"), dict) else {}
        if not u.get("deals"):
            return None
        per = _per_of(outcome)
        if state == "learned":
            return UNSETTLED_WORDS["panel_learned"].format(h=h, u=_units(u["deals"], per), l=_exact(u.get("n")),
                                                           until=_stays(_until(blk, u.get("first_T"), b["id"])))
        from . import unsettled
        s = outcome.get("settled") if isinstance(outcome.get("settled"), dict) else {}
        task = UNSETTLED_WORDS["panel_task"].format(units=UNSETTLED_WORDS["units"][per]) if p.get("rows") == "all" \
            else ""
        return UNSETTLED_WORDS["panel"].format(unit_cap=UNSETTLED_WORDS["units_cap"][per], h=h, task=task,
                                               n=unsettled.count_words(s.get("deals"), u["deals"]),
                                               l=unsettled.count_words(s.get("n"), u.get("n")),
                                               until=_out(_until(blk, u.get("first_T"), b["id"])),
                                               t=UNSETTLED_WORDS["panel_t"] if column == "T" else "")
    except Exception:
        return None


def _label_lag(bid: str) -> int | None:
    """How many of the newest profiled menus have no labelled row yet (SQL only) — None before the first profile."""
    rows = db.q("SELECT observed+calculated+speculated+ours+unstated n FROM history_profile WHERE business_id=? "
                "ORDER BY T DESC, rowid ASC LIMIT 500", (bid,))
    if not rows:
        return None
    lag = 0
    for r in rows:
        if int(r["n"] or 0):
            break
        lag += 1
    return lag


def _lag_words(b: dict, w: dict) -> dict:
    lag = _label_lag(b["id"])
    text = None
    if lag:
        from . import unsettled as U
        w = UNSETTLED_WORDS if U.horizon(b) else w
        text = (w["lag_one"] if lag == 1 else w["lag"]).format(n=_exact(lag), horizon=_horizon(b),
                                                                period=_period(b))
    return {"lag": text, "lag_menus": lag}


def _horizon(b: dict) -> str:
    from .history_menus import _clip
    p = _params(b)
    return _clip(p.get("horizon") or p.get("t_unit") or "the horizon", 80)


def _period(b: dict) -> str:
    from .history_menus import _clip
    p = _params(b)
    v = _clip(p.get("horizon") or p.get("t_unit") or "", 80)
    return f" ({v})" if v else ""


def _first(*vals: Any) -> Any:
    """The first value that is known (not None)."""
    return next((v for v in vals if v is not None), None)


def _t_range(bid: str, sch: dict | None, t: dict) -> tuple[float | None, float | None]:
    fs = _footer_stats(((sch or {}).get("menus") or {}).get("footer"), "T") or {}
    lo, hi = _num(fs.get("min")), _num(fs.get("max"))
    if lo is not None and hi is not None and hi < 0:
        return lo, hi
    r = db.q1("SELECT MIN(T) lo, MAX(T) hi, COUNT(*) n FROM history_profile WHERE business_id=?", (bid,)) or {}
    hi = _num(r.get("hi"))
    if lo is None or lo >= 0:
        lo = _num(r.get("lo")) if r.get("n") and t.get("menus") is not None and r["n"] >= t["menus"] else None
    return (lo, hi) if lo is not None and hi is not None else (None, None)


def kpis(b: dict, sch: dict | None, m: dict | None) -> list[dict]:
    from . import profile
    from . import unsettled as U
    measured = _measured(b["id"])
    h, c, s = measured.get("history") or {}, measured.get("current") or {}, measured.get("sales") or {}
    t = profile.totals(b["id"]) or {}
    outcome = profile.profitability(b["id"], b)
    blk = outcome.get("unsettled") if isinstance(outcome.get("unsettled"), dict) else {}
    inv = _inventory(b, t, blk)
    sch = sch or {}
    K, sub = WORDS["kpis"], WORDS["kpi_sub"]

    def tile(kid: str, value: Any, subtext: str = "", n: Any = None, **fmt: Any) -> dict:
        label, tip = K[kid]
        return {"id": kid, "label": label, "value": value, "sub": subtext, "tip": tip.format(**fmt) if fmt else tip,
                "n": n if isinstance(n, (int, float)) and not isinstance(n, bool) else None}

    def shown(v: Any) -> str:
        return _exact(v) if v is not None else "—"
    rows, rows_sub = h.get("rows"), ""
    menus_t = sch.get("menus") or {}
    dsc = _described(b, sch) if menus_t and (h.get("rows") is None or t.get("rows") is None) else {}
    if rows is None and menus_t.get("rows") is None and dsc.get("rows") is not None:
        rows = dsc["rows"]
    elif rows is None and menus_t.get("rows") is not None:
        t_max = _num((_footer_stats(menus_t.get("footer"), "T") or {}).get("max"))
        if t_max is not None and t_max < 0:
            rows = menus_t["rows"]
        elif t.get("rows") is not None:
            rows = t["rows"]
        else:
            rows, rows_sub = menus_t["rows"], sub["history_all"]
    elif rows is None:
        rows = t.get("rows")
    if rows_sub and dsc.get("rows") is not None:
        rows, rows_sub = dsc["rows"], ""
    nmenus = _first(h.get("menus"), t.get("menus"), dsc.get("menus"))
    nkeys = _first(h.get("keys"), t.get("keys"), dsc.get("keys"))

    def marked(x: dict, key: str, total: Any, *, menus: bool = False) -> dict:
        more = _inv_words(inv, key, total, menus=menus)
        if more:
            x["sub"] = _with(x.get("sub") or "", more)
            x["unsettled"] = inv[key]
        return x
    out = [marked(tile("history", shown(rows), rows_sub, n=rows), "rows", rows),
           marked(tile("menus", shown(nmenus), n=nmenus), "menus", nmenus, menus=True),
           tile("keys", shown(nkeys), n=nkeys)]
    lab = _first(h.get("labeled_rows"), t.get("labelled"), dsc.get("labelled"))
    out.append(marked(tile("labelled", shown(lab), sub["labelled"].format(share=f"{100 * lab / rows:.1f}%")
                           if lab is not None and rows and not rows_sub else "", n=lab), "labelled", lab))
    summary = outcome.get("summary")
    late = outcome.get("summary_unsettled") if isinstance(outcome.get("summary_unsettled"), dict) else {}
    u_lab = int(late.get("labelled") or 0) if summary and not blk.get("learned") else 0
    pct = summary.get("pct_profitable") if summary else None
    head = UNSETTLED_WORDS["outcome_rows"].format(n=_exact(summary["labelled"])) if summary else ""
    outcome_tile = tile("historical_outcomes", f"{pct:.1f}% profitable" if pct is not None else "—",
                        (U.WORDS["not_counted"].format(n=head, u=_exact(u_lab)) if u_lab else head) if summary
                        else outcome.get("empty") or "Awaiting profile")
    if summary:
        outcome_tile["metrics"] = [
            {"id": "profitable", "label": "Profitable", "value": _exact(summary["profitable"])},
            {"id": "negative", "label": "Negative", "value": _exact(summary["negative"])},
            {"id": "zero", "label": "Zero", "value": _exact(summary["zero"])},
            {"id": "median", "label": "Median", "value": profile._money(summary.get("median"), b)},
            {"id": "mean", "label": "Average", "value": profile._money(summary.get("mean"), b)},
        ]
        if u_lab:
            outcome_tile["metrics"].append({
                "id": "unsettled", "label": UNSETTLED_WORDS["outcome_metric"], "value": _exact(u_lab),
                "tip": UNSETTLED_WORDS["outcome_metric_tip"].format(h=_plain(blk.get("horizon")),
                                                                    until=_out(_until(blk, bid=b["id"])))})
            outcome_tile["unsettled"] = u_lab
        outcome_tile["summary"] = summary
    outcome_tile["tip"] += " " + (outcome.get("note") or "")
    if outcome.get("as_of"):
        outcome_tile["sub"] += f" · profiled {_ago(outcome['as_of'])}"
    out.append(outcome_tile)
    groups = t.get("groups") or {}
    if groups:
        parts = profile._parts(groups)
        names = {p["id"]: p["label"] for p in profile.PARTS}
        out.append(marked({**tile("classes", _exact(sum(parts.values())),
                                  " · ".join(f"{_exact(v)} {names[k].lower()}" for k, v in parts.items() if v),
                                  n=sum(parts.values())), "parts": dict(parts)}, "deals", sum(parts.values())))
    lo, hi = (_num(h["T_min"]), _num(h["T_max"])) if h.get("T_min") is not None else _t_range(b["id"], sch, t)
    if (lo is None or hi is None) and dsc.get("T") is not None:
        lo, hi = dsc["T"]
    if lo is not None and hi is not None:
        unit = _params(b).get("t_unit") or "T steps"
        out.append({**tile("t_range", f"{_plain(lo)} … {_plain(hi)}", t_unit=unit), "lo": lo, "hi": hi})
    nsales = _first(s.get("rows"), (sch.get("sales") or {}).get("rows"), (t.get("sales") or {}).get("rows"))
    out.append(tile("sales", shown(nsales), n=nsales))
    feats = _features(sch)
    doc = sum(1 for f in feats if meaning(m, f)["kind"] == "defined") if m else 0
    out.append({**tile("features", _exact(len(feats)), sub["features"].format(documented=_exact(doc)), n=len(feats)),
                "documented": doc})
    cur = "current_menu" in sch
    task = _first(c.get("rows"), (sch.get("current_menu") or {}).get("rows") if cur else t.get("task_rows"))
    out.append(tile("task", shown(task), n=task, source=sub["task_current"] if cur else sub["task_menus"]))
    lag = _label_lag(b["id"])
    if lag is not None:
        x = tile("lag", _exact(lag), sub["lag_one"] if lag == 1 else sub["lag"] if lag else sub["lag_none"],
                 n=lag, horizon=_horizon(b))
        if blk.get("horizon"):
            x["tip"] = UNSETTLED_WORDS["lag_tip"].format(period=_period(b))
        out.append(x)
    return out


def _window(b: dict) -> tuple[int | None, str]:
    """(how many of the newest menus the next fit sends, as last measured — None: not counted yet; the Data tab's words for the fit data amount)."""
    from . import fit_window
    measured = fit_window._measured(b["id"])
    win = fit_window.of(b)
    h = measured.get("history") or {}
    c = fit_window._counts(measured, win)
    words = fit_window._link(win, c, h)["text"]
    if not win:
        return (int(h["menus"]) if h.get("menus") is not None else None), words
    return (int(c["menus"]) if c and c.get("menus") is not None else None), words


def _notes(b: dict, blk: dict | None = None) -> list[str]:
    out = [_bias()["biased"]]
    try:
        from . import fit_window
        k, words = _window(b)
        total = (_measured(b["id"]).get("history") or {}).get("menus")
        if fit_window.of(b) and k is not None and total:
            out.append(WORDS["notes"]["window"].format(menus=_exact(k), total=_exact(total), words=words))
        else:
            out.append(WORDS["notes"]["window_all"])
    except Exception:
        pass
    try:
        from . import profile
        said = _unsettled_note(b, blk if blk is not None else _block(b), _measured(b["id"]),
                               profile.totals(b["id"]) or {})
        if said:
            out.append(said)
    except Exception:
        pass
    if p34.policy_of(b) == "observed":
        out.append(WORDS["notes"]["policy"])
    if p34.blank_of(b):
        out.append(WORDS["notes"]["blank"].format(methods=", ".join(p34.blank_of(b))))
    if b.get("label_risk"):
        from . import risk_cut
        said = risk_cut.words(b["label_risk"])
        if said:
            out.append(WORDS["notes"]["risk"].format(words=said))
    return out


def _raw_totals(b: dict) -> dict:
    """data/raw's totals from the newest growth sample (raw_bytes, raw_files, raw_newest — SQL only), else from the top folders' walk."""
    r = db.q1("SELECT raw_bytes, raw_files, raw_newest, raw_partial FROM data_samples WHERE business_id=? AND "
              "raw_files IS NOT NULL ORDER BY ts DESC, id DESC LIMIT 1", (b["id"],))
    if r:
        return {"files": int(r["raw_files"] or 0), "bytes": int(r["raw_bytes"] or 0), "newest": r["raw_newest"],
                "partial": bool(r.get("raw_partial"))}
    return {}


def raw_summary(b: dict) -> dict:
    """The overview's raw card: {files, bytes, bytes_text, newest, newest_text, top: [{path, files, bytes, bytes_text}] (the 8 biggest folders), partial, text}."""
    w = WORDS["raw"]
    top = _top_folders(b)
    walked = {"files": sum(x["files"] for x in top["dirs"]) + top["files"],
              "bytes": sum(x["bytes"] for x in top["dirs"]) + top["bytes"],
              "newest": top["newest"], "partial": top["partial"]} if top["exists"] else {}
    tot = _raw_totals(b) or walked
    if not tot.get("files") and walked.get("files"):
        tot = walked
    if not tot.get("files") and not tot.get("partial"):
        return {"files": 0, "bytes": 0, "bytes_text": _size(0), "newest": None, "newest_text": "", "top": [],
                "partial": False, "text": w["link"] if top.get("link") else w["text_none"], "title": w["title"],
                "tip": w["tip"]}
    ge = f"{w['partial']} " if tot.get("partial") else ""
    dirs = sorted(top["dirs"], key=lambda x: -x["bytes"])[:8]
    return {"files": tot["files"], "bytes": tot["bytes"], "bytes_text": _size(tot["bytes"]), "newest": tot["newest"],
            "newest_text": _ago(tot["newest"]), "partial": bool(tot.get("partial") or top["partial"]),
            "top": [{"path": d["name"], "files": d["files"], "bytes": d["bytes"], "bytes_text": _size(d["bytes"]),
                     "partial": d["partial"], "addressable": d.get("addressable", True)} for d in dirs],
            "text": w["text"].format(files=ge + _n(tot["files"], "file", "files"), size=ge + _size(tot["bytes"]),
                                     newest=_ago(tot["newest"]) or "—"),
            "title": w["title"], "tip": w["tip"]}


def overview(b: dict) -> dict:
    """GET …/analyst: everything instant (see the module's docstring)."""
    sch = _schemas(b)
    m = meanings(b)
    feats = _features(sch)
    doc = sum(1 for f in feats if meaning(m, f)["kind"] == "defined")
    bid = b["id"]
    w = {k: WORDS[k] for k in ("title", "intro", "read_only", "read_only_tip", "views", "agent", "dictionary",
                               "guide")}
    w["checks"] = WORDS["checks"]
    w["filter_bar"] = {"scope_label": WORDS["scope_label"], "scope_tip": WORDS["scope_label_tip"],
                       "scopes": [{"id": x, "label": WORDS["scope"][x], "tip": WORDS["scope_tips"][x]} for x in SCOPES],
                       "ops": WORDS["ops"], "per": _per_words(), "per_tip": WORDS["per_tip"],
                       "filters_none": WORDS["filters_none"], "copy_api": WORDS["copy_api"],
                       "copy_api_tip": WORDS["copy_api_tip"]}
    tables = tables_view(b, sch)
    blk = _block(b)
    from . import history_menus
    return {
        "menu_views": history_menus.views(),
        "business": business_view(b), "words": w, "tables": tables, "raw": raw_summary(b), "kpis": kpis(b, sch, m),
        "meanings": {"features": len(feats), "documented": doc,
                     "text": WORDS["meanings"]["text"].format(documented=_exact(doc),
                                                              features=_n(len(feats), "feature", "features"),
                                                              have="has" if doc == 1 else "have")
                     if feats else WORDS["meanings"]["text_none"], "sources": meaning_sources(b, m)},
        "links": [{"label": label, "href": f"#/b/{bid}/{path}", "tip": tip} for label, path, tip in WORDS["links"]],
        "empty": None if any(t["present"] for t in tables) else WORDS["empty"],
        "notes": _notes(b, blk), "tools": TOOLS, "checks_api": api_of(bid, "checks", {"seed": 1}),
        **({"unsettled": blk} if blk.get("horizon") else {}),
        "dictionary_api": f"api/businesses/{bid}/analyst/dictionary.md",
        "guide_url": f"api/businesses/{bid}/analyst/guide", "prompt_api": f"api/businesses/{bid}/analyst/prompt",
        "readable": sch is not None}



def _since(bid: str) -> dict:
    """{table: {column: {version, at}}}: the first data version whose stored tables list each column (SQL only) — a feature added late is blank on the older menus, and this says why."""
    out: dict = {}
    for r in db.q("SELECT version, created_at, tables FROM data_versions WHERE business_id=? ORDER BY version",
                  (bid,)):
        for n, t in (db.jload(r["tables"], {}) or {}).items():
            cols = (t or {}).get("columns") or [] if isinstance(t, dict) else []
            seen = out.setdefault(n, {})
            for c in cols:
                if c not in seen:
                    seen[c] = {"version": r["version"], "at": r["created_at"]}
    return out


def _peek(b: dict, sp: dict, sch: dict) -> dict | None:
    """A ready (or stale) answer of `sp` if one is kept — never starts a job (the dictionary, `on_task`)."""
    sigs = _sigs(sch, sp["reads"])
    base = _base(b, sp)
    with _lock:
        e = _ready.get(base + (sigs,))
        if e is None and _by_base.get(base) is not None:
            e = _ready.get(_by_base[base])
    return json.loads(e.body) if e is not None else None


def _stats_index(d: dict | None) -> dict:
    cols = (d or {}).get("columns") or []
    return {c["name"]: c for c in cols if isinstance(c, dict) and "name" in c}


def _copy_types(b: dict, table: str, t: dict) -> dict:
    if t.get("footer") is not None or t["path"].suffix == ".parquet":
        return {}
    from . import ram
    from .analyst_child import COPY_VERSION
    try:
        st = os.stat(t["path"])
        h = hashlib.sha1(f"{t['path']}|{st.st_mtime_ns}|{st.st_size}|{COPY_VERSION}".encode()).hexdigest()[:16]
        copy = pathlib.Path(ram.scratch_root()) / b["id"] / "analyst" / "cache" / f"{table}-{h}.parquet"
        if not stat.S_ISREG(os.lstat(copy).st_mode):
            return {}
    except (OSError, ValueError):
        return {}
    fo = _footer(copy)
    return dict(fo["types"]) if fo else {}


def _types(b: dict, table: str, t: dict, idx: dict) -> dict:
    types = dict(t["types"])
    if t.get("footer") is None:
        types.update(_copy_types(b, table, t))
        types.update({c: e["type"] for c, e in idx.items() if isinstance(e.get("type"), str) and c in types})
    return types


def columns_view(b: dict, table: str, sch: dict, m: dict, stats: dict | None, task: dict | None) -> list[dict]:
    from . import p34_columns
    t = sch[table]
    fo = t["footer"]
    idx = _stats_index(stats)
    types = _types(b, table, t, idx)
    since = (_since(b["id"]).get(table) or {})
    first = min((v["version"] for v in since.values()), default=None)
    feats = set(_features(sch)) if table == "menus" else set()
    cur = sch.get("current_menu")
    task_idx = _stats_index(task)
    roles = {r["id"]: r for r in WORDS["roles"]}
    found = p34_columns.marks(b) if table in ("menus", "current_menu") else {}
    since_key = "since" if table in ("menus", "current_menu") else "since_rows"
    out = []
    for c in t["columns"]:
        kind = t["kinds"].get(c, "other")
        r = role(table, c, kind)
        on_task = None
        if table == "menus":
            if cur is not None:
                on_task = c in cur["columns"]
            elif c in task_idx:
                e = task_idx[c]
                on_task = not (e.get("count") == 0 or (e.get("nulls") is not None and e.get("nulls") == e.get("count")))
        s = since.get(c)
        out.append({"name": c, "role": r, "role_label": roles[r]["label"], "role_tip": roles[r]["tip"],
                    "type": types.get(c), "kind": kind if kind != "other" else "text", "meaning": meaning(m, c, table),
                    "footer": _footer_stats(fo, c),
                    "stats": idx.get(c), "on_task": on_task,
                    "missing_on_task": bool(c in feats and on_task is False),
                    "since": ({**s, "at_text": _when(s["at"]), "first": True} if s["version"] == first else
                              {**s, "at_text": _when(s["at"]), "first": False,
                               "text": WORDS["features"][since_key].format(version=s["version"], at=_when(s["at"])),
                               "tip": WORDS["features"]["since_tip"]})
                    if s else None, **({"p34": found[c]} if c in found else {})})
    return out


def _when(ts: Any) -> str:
    return time.strftime("%d %b %Y", time.gmtime(float(ts))) if ts else ""


def _sampled_words(sampled: Any, n: Any, of: Any) -> str | None:
    if not sampled or _num(n) is None:
        return None
    if _num(of) is None or _num(of) <= _num(n):
        return WORDS["features"]["sampled"].format(n=_exact(n))
    return WORDS["features"]["sampled_of"].format(n=_exact(n), of=_exact(of))


def _intro_over(p: dict, table: str, task_from: str) -> str:
    f = WORDS["features"]
    scope = p.get("rows") if table == "menus" else "all"
    over = f["intro_over"].get(scope or "history", f["intro_over"]["history"]).format(task=task_from, table=table)
    return f["intro_filtered"].format(over=over) if p.get("f") else over


def features_words(p: dict | None = None, table: str = "menus", task_from: str = "menus") -> dict:
    """The Features view's words — `intro` over the rows the answer's statistics cover (_intro_over: the default scope, the history rows, without `p`)."""
    f = WORDS["features"]
    return {"title": f["title"], "intro": f["intro"].format(over=_intro_over(p or {"rows": "history"}, table,
                                                                                task_from)),
            "columns": {k: {"label": v[0], "tip": v[1]} for k, v in f["columns"].items()},
            "search_placeholder": f["search_placeholder"], "search_tip": f["search_tip"], "roles": WORDS["roles"],
            "undocumented": f["undocumented"], "running": f["running"], "sampled": f["sampled"],
            "on_task_no": f["on_task_no"], "missing_on_task": f["missing_on_task"], "csv": f["csv"],
            "csv_tip": f["csv_tip"], "scopes": f["scopes"], **{k: v for k, v in _bias().items() if k != "judge"},
            "copy_api": WORDS["copy_api"], "copy_api_tip": WORDS["copy_api_tip"]}



_raw_cache: "collections.OrderedDict[tuple, tuple]" = collections.OrderedDict()
_raw_top: dict[str, tuple] = {}
_raw_locks: dict[str, threading.Lock] = {}
RAW_CACHED_MAX = 400_000
UNWALKED = (None, None, None, True)


class _Budget:
    """One request's walk: RAW_ENTRIES entries and RAW_S seconds shared by every folder it totals."""

    def __init__(self, entries: int = RAW_ENTRIES, seconds: float = RAW_S):
        self.left, self.until, self.out = entries, time.monotonic() + seconds, False

    def spend(self) -> bool:
        self.left -= 1
        if self.left < 0 or (self.left % 256 == 0 and time.monotonic() > self.until):
            self.out = True
        return not self.out

    def enter(self) -> bool:
        if not self.out and time.monotonic() > self.until:
            self.out = True
        return not self.out


def _utf8(name: str) -> bool:
    try:
        name.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _walk(dfd: int, budget: _Budget, depth: int = 0) -> dict:
    acc = {"files": 0, "bytes": 0, "newest": None, "partial": False}
    subdirs = []
    try:
        with os.scandir(dfd) as it:
            for e in it:
                if not budget.spend():
                    acc["partial"] = True
                    break
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    subdirs.append(e.name)
                elif stat.S_ISREG(st.st_mode):
                    acc["files"] += 1
                    acc["bytes"] += st.st_size
                    acc["newest"] = max(acc["newest"] or 0, st.st_mtime)
    except OSError:
        return acc
    for name in subdirs:
        if budget.out or depth >= RAW_DEPTH or not budget.enter():
            acc["partial"] = True
            break
        try:
            cfd = os.open(name, _O_DIR, dir_fd=dfd)
        except OSError:
            continue
        try:
            sub = _walk(cfd, budget, depth + 1)
        finally:
            os.close(cfd)
        acc["files"] += sub["files"]
        acc["bytes"] += sub["bytes"]
        if sub["newest"]:
            acc["newest"] = max(acc["newest"] or 0, sub["newest"])
        acc["partial"] = acc["partial"] or sub["partial"]
    return acc


def _raw_parts(path: Any, *, file: bool = False) -> list[str]:
    """A path under data/raw as its parts — refused: NUL, absolute, `..`, a money record or key name (maintenance.NEVER)."""
    from .maintenance import NEVER
    s = str(path or "")
    if "\x00" in s or s.startswith("/") or s.startswith("\\") or len(s) > 4096:
        raise Refused(400, WORDS["raw"]["bad_path"])
    parts = [x for x in s.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        raise Refused(400, WORDS["raw"]["bad_path"])
    if file and parts and blocked(parts[-1]):
        raise Refused(403, WORDS["raw"]["blocked"])
    if any(x in NEVER for x in parts):
        raise Refused(403, WORDS["raw"]["never"])
    return parts


def _blocked_text(name: str) -> str | None:
    from .maintenance import NEVER
    return WORDS["raw"]["blocked"] if blocked(name) else WORDS["raw"]["never"] if name in NEVER else None


def _raw_dir(b: dict, parts: list[str]) -> int:
    """data/raw/<parts>'s fd — data/raw itself as a link is refused with words, so is any link on the way."""
    root = _root(b)
    try:
        return _open_dir(root, ["data", "raw", *parts])
    except FileNotFoundError:
        if not os.path.lexists(os.path.join(root, "data", "raw")):
            raise Refused(404, WORDS["raw"]["missing"]) from None
        raise Refused(404, WORDS["raw"]["not_found"]) from None
    except OSError:
        if _is_link(os.path.join(root, "data", "raw")) or _is_link(os.path.join(root, "data")):
            raise Refused(403, WORDS["raw"]["link"]) from None
        raise Refused(403, WORDS["raw"]["not_dir"] + " (or a link — not followed)") from None


def _raw_open(b: dict, parts: list[str]) -> int:
    """A raw file's fd (O_NOFOLLOW at every step) — blocked names refused before anything is opened."""
    if not parts:
        raise Refused(400, WORDS["raw"]["not_file"])
    if blocked(parts[-1]):
        raise Refused(403, WORDS["raw"]["blocked"])
    dfd = _raw_dir(b, parts[:-1])
    try:
        fd = os.open(parts[-1], _O_FILE, dir_fd=dfd)
    except FileNotFoundError:
        raise Refused(404, WORDS["raw"]["not_found"]) from None
    except OSError:
        raise Refused(403, WORDS["raw"]["not_file"] + " (or a link — not followed)") from None
    finally:
        os.close(dfd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Refused(400, WORDS["raw"]["not_file"])
    return fd


def blocked(name: str) -> bool:
    n = name.lower()
    return any(fnmatch.fnmatchcase(n, pat) for pat in BLOCKED)


def file_kind(name: str) -> tuple[str, bool]:
    """(json | jsonl | csv | tsv | parquet | text | archive | file, gzip?) from the name."""
    n = name.lower()
    gz = n.endswith(".gz")
    n = n[:-3] if gz else n
    ext = n.rsplit(".", 1)[-1] if "." in n else ""
    kind = {"json": "json", "jsonl": "jsonl", "ndjson": "jsonl", "csv": "csv", "tsv": "tsv", "parquet": "parquet",
            "txt": "text", "log": "text", "md": "text", "html": "text", "htm": "text", "xml": "text", "yaml": "text",
            "yml": "text", "zip": "archive", "tar": "archive", "7z": "archive", "tgz": "archive"}.get(ext, "file")
    return kind, gz


def _kind_words(kind: str, gz: bool) -> str:
    w = WORDS["raw"]["kinds"].get(kind, kind)
    return WORDS["raw"]["gz"].format(kind=w) if gz else w


def _lock_of(bid: str) -> threading.Lock:
    with _lock:
        return _raw_locks.setdefault(bid, threading.Lock())


def _top_folders(b: dict) -> dict:
    now = time.time()
    with _lock:
        hit = _raw_top.get(b["id"])
    if hit and now - hit[0] < RAW_TOP_TTL:
        return hit[1]
    out = {"exists": False, "link": False, "dirs": [], "files": 0, "bytes": 0, "newest": None, "partial": False}
    lk = _lock_of(b["id"])
    if not lk.acquire(timeout=RAW_S + 1):
        return out
    try:
        try:
            dfd = _raw_dir(b, [])
        except Refused as e:
            out["link"] = e.text == WORDS["raw"]["link"]
            return out
        out["exists"] = True
        budget = _Budget(RAW_ENTRIES, RAW_TOP_S)
        try:
            entries = []
            with os.scandir(dfd) as it:
                for e in it:
                    if not budget.spend():
                        out["partial"] = True
                        break
                    try:
                        entries.append((e.name, e.stat(follow_symlinks=False)))
                    except OSError:
                        continue
            for name, st in entries:
                if stat.S_ISREG(st.st_mode):
                    out["files"] += 1
                    out["bytes"] += st.st_size
                    out["newest"] = max(out["newest"] or 0, st.st_mtime)
                elif stat.S_ISDIR(st.st_mode):
                    ok = _utf8(name)
                    shown = {"name": name if ok else os.fsencode(name).decode("utf-8", "replace"), "addressable": ok}
                    if budget.out or not budget.enter():
                        out["partial"] = True
                        out["dirs"].append({**shown, "files": 0, "bytes": 0, "newest": None, "partial": True})
                        continue
                    try:
                        cfd = os.open(name, _O_DIR, dir_fd=dfd)
                    except OSError:
                        continue
                    try:
                        out["dirs"].append({**shown, **_walk(cfd, budget)})
                    finally:
                        os.close(cfd)
        finally:
            os.close(dfd)
        out["partial"] = out["partial"] or any(d["partial"] for d in out["dirs"])
        with _lock:
            if len(_raw_top) > 500:
                _raw_top.clear()
            _raw_top[b["id"]] = (now, out)
        return out
    finally:
        lk.release()


def raw_listing(b: dict, path: str, *, sort: str = "name", desc: bool = False, offset: int = 0,
                limit: int = RAW_LIMIT_DEFAULT) -> dict:
    w = WORDS["raw"]
    parts = _raw_parts(path)
    rel = "/".join(parts)
    sort = sort if sort in ("name", "size", "mtime") else "name"
    limit = max(1, min(int(limit), RAW_LIMIT_MAX))
    offset = max(0, int(offset))
    bid = b["id"]
    lk = _lock_of(bid)
    got = lk.acquire(timeout=RAW_S + 1)
    try:
        dfd = _raw_dir(b, parts)
        try:
            budget = _Budget()
            dirs: list[tuple] = []
            files: list[tuple] = []
            others = not_utf8 = 0
            with os.scandir(dfd) as it:
                for e in it:
                    if not budget.spend():
                        break
                    if not _utf8(e.name):
                        not_utf8 += 1
                        continue
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        dirs.append((e.name, st.st_mtime))
                    elif stat.S_ISREG(st.st_mode):
                        files.append((e.name, st.st_size, st.st_mtime))
                    else:
                        others += 1
            now = time.time()
            with _lock:
                hit = _raw_cache.get((bid, rel))
            totals = hit[1] if hit and (now - hit[0] < RAW_LIST_TTL or not got) else {}
            if not totals:
                for name, _mt in sorted(dirs):
                    if not got or budget.out or not budget.enter():
                        totals[name] = UNWALKED
                        continue
                    try:
                        cfd = os.open(name, _O_DIR, dir_fd=dfd)
                    except OSError:
                        continue
                    try:
                        t = _walk(cfd, budget)
                    finally:
                        os.close(cfd)
                    totals[name] = (t["files"], t["bytes"], t["newest"], t["partial"])
                if got:
                    _raw_keep((bid, rel), now, totals)
        finally:
            os.close(dfd)
    finally:
        if got:
            lk.release()
    keyf = {"name": lambda x: x[0].casefold(), "size": lambda x: x[1], "mtime": lambda x: x[2]}[sort]
    drows = [(n, (totals.get(n) or UNWALKED)[1] or 0, (totals.get(n) or UNWALKED)[2] or mt, n) for n, mt in dirs]
    frows = [(n, size, mt, None) for n, size, mt in files]
    drows.sort(key=keyf, reverse=desc)
    frows.sort(key=keyf, reverse=desc)
    entries = [("d", x) for x in drows] + [("f", x) for x in frows]
    page = entries[offset:offset + limit]
    base = f"api/businesses/{bid}/analyst/raw"
    out_dirs, out_files = [], []
    for kind, x in page:
        p = f"{rel}/{x[0]}" if rel else x[0]
        q = urllib.parse.quote(p, safe="/")
        if kind == "d":
            files_n, nbytes, newest, part = totals.get(x[0]) or (None, None, None, False)
            out_dirs.append({"name": x[0], "path": p, "files": files_n, "bytes": nbytes,
                             "bytes_text": _size(nbytes) if nbytes is not None else "—",
                             "newest_text": _ago(newest), "partial": bool(part), "api": f"{base}?path={q}"})
            continue
        fk, gz = file_kind(x[0])
        why = _blocked_text(x[0])
        blk = why is not None
        out_files.append({"name": x[0], "path": p, "bytes": x[1], "bytes_text": _size(x[1]),
                          "modified": x[2], "modified_text": _ago(x[2]), "kind": fk, "gzip": gz,
                          "kind_label": _kind_words(fk, gz), "blocked": blk, "blocked_text": why,
                          "preview_api": None if blk else f"{base}/preview?path={q}",
                          "download_url": None if blk else f"{base}/file?path={q}"})
    crumbs = [{"name": w["root"], "path": "", "tip": w["root_tip"]}]
    for i, part in enumerate(parts):
        crumbs.append({"name": part, "path": "/".join(parts[:i + 1])})
    partial = budget.out or any(t[3] for t in totals.values())
    return {"path": rel, "parts": crumbs, "dirs": out_dirs, "files": out_files, "total_dirs": len(dirs),
            "total_files": len(files), "others": others + not_utf8, "not_utf8": not_utf8, "offset": offset,
            "limit": limit, "sort": sort, "desc": desc, "partial": partial,
            "summary": w["summary"].format(dirs=_n(len(dirs), "folder", "folders"),
                                           files=_n(len(files), "file", "files")),
            "words": {k: w[k] for k in ("title", "columns", "column_tips", "preview", "preview_tip", "file",
                                        "file_tip", "sorts", "sort_tip", "pager", "blocked")}
            | {"budget": w["budget"] if partial else None,
               "not_utf8": (w["not_utf8_one"] if not_utf8 == 1 else w["not_utf8"].format(n=_exact(not_utf8)))
               if not_utf8 else None}}


def _raw_keep(key: tuple, at: float, totals: dict) -> None:
    with _lock:
        for k in [k for k, v in _raw_cache.items() if at - v[0] >= RAW_LIST_TTL]:
            del _raw_cache[k]
        _raw_cache[key] = (at, totals)
        _raw_cache.move_to_end(key)
        held = sum(len(v[1]) for v in _raw_cache.values())
        while len(_raw_cache) > 1 and (len(_raw_cache) > RAW_KEPT or held > RAW_CACHED_MAX):
            _k, (_at, old) = _raw_cache.popitem(last=False)
            held -= len(old)


PACKED_UNREADABLE = {"7z": "7-Zip", "zstd": "zstd", "rar": "RAR", "lz4": "LZ4"}
ZIP_NAMES_MAX = 20_000
CRED_PROBE = "Zq81LmNoPqRsTuVwXyZ12345"


def _magic(fd: int) -> str | None:
    """How the file is packed, from its first bytes — never its name (a gzip saved as resp.json, a .gz that is not one, a .tgz): gzip | zip | bz2 | xz | 7z | zstd | rar | lz4, or None (as it is)."""
    return _magic_of(os.pread(fd, 8, 0))


def _magic_of(m: bytes) -> str | None:
    if m[:2] == b"\x1f\x8b":
        return "gzip"
    if m[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return "zip"
    if m[:3] == b"BZh":
        return "bz2"
    if m[:6] == b"\xfd7zXZ\x00":
        return "xz"
    if m[:6] == b"7z\xbc\xaf\x27\x1c":
        return "7z"
    if m[:4] == b"\x28\xb5\x2f\xfd":
        return "zstd"
    if m[:6] == b"Rar!\x1a\x07":
        return "rar"
    if m[:4] == b"\x04\x22\x4d\x18":
        return "lz4"
    return None


def _decompressor(packed: str) -> Any:
    if packed == "gzip":
        return zlib.decompressobj(16 + zlib.MAX_WBITS)
    if packed == "bz2":
        import bz2
        return bz2.BZ2Decompressor()
    import lzma
    return lzma.LZMADecompressor()


def _head(fd: int, packed: str | None, size: int, want: int) -> tuple[bytes, bool, bool]:
    if packed not in ("gzip", "bz2", "xz"):
        data = os.pread(fd, want + 1, 0)
        return data[:want], len(data) > want or size > want, True
    import lzma
    d = _decompressor(packed)
    out, pos, ok, stop = bytearray(), 0, True, False
    try:
        while not stop and len(out) <= want and pos < min(size, GZ_READ_MAX):
            chunk = os.pread(fd, 65536, pos)
            if not chunk:
                break
            pos += len(chunk)
            data = chunk
            while len(out) <= want:
                out += d.decompress(data, want + 1 - len(out))
                data = d.unconsumed_tail if packed == "gzip" else b""
                if d.eof:
                    data = d.unused_data + data
                    d = _decompressor(packed)
                    if not data:
                        break
                    if _magic_of(data[:8]) != packed:
                        stop = True
                        break
                    continue
                if not data and (packed == "gzip" or d.needs_input):
                    break
    except (zlib.error, OSError, EOFError, ValueError, lzma.LZMAError):
        ok = False
    return bytes(out[:want]), len(out) > want or pos < size, ok


def _cut_masked(text: str, n: int, vals: list[str]) -> str:
    s = _mask(text[:n + MASK_REACH], vals)
    return s[:n] + ("…" if len(s) > n or len(text) > n + MASK_REACH else "")


def _cell_text(v: Any, vals: list[str]) -> Any:
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False, default=str)
    if isinstance(v, str):
        return _cut_masked(v, CELL_MAX, vals)
    return v


def _cred_hit(key: Any, v: Any, vals: list[str]) -> bool:
    from . import secretscan
    if v is None or isinstance(v, (bool, int, float)):
        return False
    text = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    probe = f"{json.dumps(str(key), ensure_ascii=False)}: {json.dumps(text[:MASK_REACH], ensure_ascii=False)}"
    return bool(secretscan.find(probe, values=vals))


def _keyed(key: Any, v: Any, vals: list[str]) -> Any:
    """A value shown under its key or column: the whole cell blanked when it is a credential there (never a partly masked one — the keyword's value stops at a space, a remainder could show), else _cell_text."""
    from . import secretscan
    return secretscan.MASK if _cred_hit(key, v, vals) else _cell_text(v, vals)


def _cred_cols(names: list, vals: list[str]) -> set[int]:
    from . import secretscan
    return {i for i, n in enumerate(names)
            if secretscan.find(f"{json.dumps(str(n), ensure_ascii=False)}: \"{CRED_PROBE}\"", values=[])}


def _outline(v: Any, lines: list[str], vals: list[str], name: str = "$", depth: int = 0, key: Any = None) -> None:
    """A JSON value's outline: `key: type (n items) e.g. value`, OUTLINE_DEPTH deep, OUTLINE_LINES lines; a list shows its first item."""
    if len(lines) >= OUTLINE_LINES:
        return
    pad = "  " * depth
    if isinstance(v, dict):
        lines.append(f"{pad}{name}: object ({_n(len(v), 'key', 'keys')})")
        if depth < OUTLINE_DEPTH:
            for k, x in list(v.items())[:60]:
                _outline(x, lines, vals, _cut_masked(str(k), 60, vals), depth + 1, key=k)
    elif isinstance(v, list):
        lines.append(f"{pad}{name}: list ({_n(len(v), 'item', 'items')})")
        if v and depth < OUTLINE_DEPTH:
            _outline(v[0], lines, vals, "[0]", depth + 1, key=key)
    else:
        t = ("null" if v is None else "true/false" if isinstance(v, bool) else "number"
             if isinstance(v, (int, float)) else "text")
        from . import secretscan
        ex = secretscan.MASK if key is not None and _cred_hit(key, v, vals) else \
            _cut_masked(json.dumps(v, ensure_ascii=False), 60, vals)
        lines.append(f"{pad}{name}: {t} e.g. {ex}")


def _table_cells(names: list, rows: list[list], vals: list[str]) -> list[list]:
    """A preview table's rows: a credential column's cells checked with their column's name (_keyed), the others masked whole then cut (_cell_text)."""
    cred = _cred_cols(names, vals)
    return [[_keyed(names[i], c, vals) if i in cred and i < len(names) else _cell_text(c, vals)
             for i, c in enumerate(r)] for r in rows]


def _csv_masked(rows: list[list[str]], delim: str, vals: list[str]) -> str | None:
    """A csv head written again with every cell of a credential column that holds one blanked — None when there is none (the head stays as it is)."""
    from . import secretscan
    if not rows:
        return None
    cred = _cred_cols(rows[0], vals)
    if not cred:
        return None
    hit = False
    safe = [rows[0]]
    for r in rows[1:]:
        r = list(r)
        for i in cred:
            if i < len(r) and _cred_hit(rows[0][i], r[i], vals):
                r[i], hit = secretscan.MASK, True
        safe.append(r)
    if not hit:
        return None
    buf = io.StringIO()
    csv.writer(buf, delimiter=delim, lineterminator="\n").writerows(safe)
    return buf.getvalue()


def raw_preview(b: dict, path: str) -> dict:
    from . import secretscan
    w = WORDS["raw"]
    parts = _raw_parts(path, file=True)
    fd = _raw_open(b, parts)
    vals = secretscan.own_values()
    try:
        size = os.fstat(fd).st_size
        kind, gz = file_kind(parts[-1])
        packed = _magic(fd)
        gz = packed == "gzip"
        out: dict[str, Any] = {"path": "/".join(parts), "name": parts[-1], "kind": kind, "gzip": gz,
                               "kind_label": _kind_words(kind, gz), "bytes": size, "bytes_text": _size(size),
                               "head": None, "truncated": False, "outline": None, "table": None, "note": None,
                               "download_url": "api/businesses/{}/analyst/raw/file?path={}".format(
                                   b["id"], urllib.parse.quote("/".join(parts), safe="/"))}
        if kind == "parquet" and not packed:
            out["table"], out["note"] = _parquet_preview(fd, vals)
            return out
        head, more, ok = _head(fd, packed, size, HEAD_BYTES)
        if not ok and not head:
            out["note"] = w["unpack_bad"]
            return out
        if b"\x00" in head:
            out["note"] = w["binary"]
            return out
        text = head.decode("utf-8", "replace")
        out["head"], out["truncated"] = _mask(text, vals), more or not ok
        if more or not ok:
            out["note"] = w["truncated"] if ok else w["unpack_part"]
        lines = text.splitlines()
        if (more or not ok) and lines:
            lines = lines[:-1]
        if kind == "json" and not packed:
            if size <= OUTLINE_MAX:
                try:
                    doc = json.loads(os.pread(fd, size, 0).decode("utf-8", "replace"))
                    outline: list[str] = []
                    _outline(doc, outline, vals)
                    out["outline"] = outline
                    del doc
                except (ValueError, RecursionError):
                    out["note"] = w["outline_bad"]
            else:
                out["note"] = w["outline_big"]
        elif kind in ("csv", "tsv"):
            delim = "\t" if kind == "tsv" else ","
            try:
                rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
            except csv.Error:
                rows = []
            if rows:
                safe = _csv_masked(rows, delim, vals)
                if safe is not None:
                    out["head"] = _mask(safe, vals)
                out["table"] = {"columns": [_cell_text(c, vals) for c in rows[0]],
                                "rows": _table_cells(rows[0], rows[1:PREVIEW_ROWS], vals)}
        elif kind == "jsonl":
            recs = []
            for ln in lines[:PREVIEW_ROWS]:
                try:
                    recs.append(json.loads(ln))
                except (ValueError, RecursionError):
                    continue
            cols = list(dict.fromkeys(k for r in recs if isinstance(r, dict) for k in r))[:PARQUET_COLS]
            if cols:
                out["table"] = {"columns": [_cell_text(c, vals) for c in cols],
                                "rows": _table_cells(cols, [[r.get(c) for c in cols] for r in recs
                                                            if isinstance(r, dict)], vals)}
        return out
    finally:
        os.close(fd)


def _inf_text(v: Any) -> Any:
    if isinstance(v, float) and math.isinf(v):
        return "inf" if v > 0 else "-inf"
    return _clean(v)


def _parquet_preview(fd: int, vals: list[str]) -> tuple[dict | None, str | None]:
    import pyarrow.parquet as pq
    w = WORDS["raw"]
    try:
        with os.fdopen(os.dup(fd), "rb") as fh:
            pf = pq.ParquetFile(fh, pre_buffer=False)
            schema = pf.schema_arrow
            cols = list(schema.names)
            table = {"columns": cols[:200], "types": [_type_text(f.type) for f in schema][:200], "rows": []}
            md = pf.metadata
            if not md.num_row_groups:
                return table, None
            if md.row_group(0).total_byte_size > PARQUET_GROUP_MAX:
                return table, w["parquet_big"]
            t = pf.read_row_group(0, columns=cols[:PARQUET_COLS]).slice(0, PARQUET_ROWS)
            table["columns"] = cols[:PARQUET_COLS]
            table["types"] = table["types"][:PARQUET_COLS]
            table["rows"] = _table_cells(cols[:PARQUET_COLS], [[_inf_text(v) for v in row.values()]
                                                               for row in t.to_pylist()], vals)
            return table, (None if len(cols) <= PARQUET_COLS else f"The first {PARQUET_COLS} of {len(cols)} columns.")
    except Exception:
        return None, w["parquet_bad"]


def _csv_cred(text: str, delim: str, vals: list[str]) -> bool:
    """A csv's first SCAN_ROWS rows hold a credential under a credential's column name (the scan of the bare text never sees a header beside its value)."""
    try:
        it = csv.reader(io.StringIO(text), delimiter=delim)
        head = next(it, None)
        if not head:
            return False
        cred = _cred_cols(head, vals)
        if not cred:
            return False
        for n, r in enumerate(it):
            if n >= SCAN_ROWS:
                break
            if any(i < len(r) and _cred_hit(head[i], r[i], vals) for i in cred):
                return True
    except csv.Error:
        return False
    return False


def _archive_refusal(fd: int, packed: str | None, head: bytes, vals: list[str]) -> str | None:
    import tarfile
    import zipfile
    w = WORDS["raw"]
    if head[257:262] == b"ustar":
        try:
            with tarfile.open(fileobj=io.BytesIO(head), mode="r:") as tf:
                while True:
                    m = tf.next()
                    if m is None:
                        break
                    if blocked(os.path.basename(m.name)):
                        return w["blocked_inside"].format(name=os.path.basename(m.name)[:80])
        except (tarfile.TarError, EOFError, OSError, ValueError):
            pass
    if packed != "zip":
        return None
    try:
        with os.fdopen(os.dup(fd), "rb") as fh, zipfile.ZipFile(fh) as z:
            infos = z.infolist()
            for info in infos[:ZIP_NAMES_MAX]:
                if blocked(os.path.basename(info.filename.rstrip("/"))):
                    return w["blocked_inside"].format(name=os.path.basename(info.filename.rstrip("/"))[:80])
            left = SCAN_BYTES
            for info in infos:
                if left <= 0:
                    break
                if info.is_dir():
                    continue
                if info.flag_bits & 0x1:
                    return w["packed"].format(what="an encrypted zip")
                with z.open(info) as m:
                    data = m.read(left)
                left -= len(data)
                hits = _scan(data.decode("utf-8", "replace"), vals)
                if hits:
                    from . import secretscan
                    return w["secret"].format(what=secretscan.KINDS.get(hits[0]["kind"], "a secret"))
    except Exception:
        return w["packed"].format(what="a zip the scan cannot open")
    return None


def raw_file(b: dict, path: str) -> StreamingResponse:
    from . import secretscan
    w = WORDS["raw"]
    parts = _raw_parts(path, file=True)
    fd = _raw_open(b, parts)
    why = None
    try:
        size = os.fstat(fd).st_size
        vals = secretscan.own_values()
        kind, _gz = file_kind(parts[-1])
        packed = _magic(fd)
        raw = os.pread(fd, SCAN_BYTES, 0)
        hits = _scan(raw.decode("utf-8", "replace"), vals)
        head = raw
        if not hits and packed in PACKED_UNREADABLE:
            why = w["packed"].format(what=PACKED_UNREADABLE[packed])
        elif not hits and packed in ("gzip", "bz2", "xz"):
            head, _more, ok = _head(fd, packed, size, SCAN_BYTES)
            hits = _scan(head.decode("utf-8", "replace"), vals)
            if not hits and not ok:
                why = w["packed"].format(what=f"a {packed} stream that does not unpack")
        if not hits and why is None:
            why = _archive_refusal(fd, packed, head, vals)
        if not hits and why is None and kind in ("csv", "tsv") and packed in (None, "gzip", "bz2", "xz"):
            if _csv_cred(head.decode("utf-8", "replace"), "\t" if kind == "tsv" else ",", vals):
                why = w["secret"].format(what=secretscan.KINDS["password"])
        if hits:
            why = w["secret"].format(what=secretscan.KINDS.get(hits[0]["kind"], "a secret"))
    except BaseException:
        os.close(fd)
        raise
    if why:
        os.close(fd)
        raise Refused(403, why)
    return StreamingResponse(_stream(fd, size), media_type="application/octet-stream",
                             headers={"Content-Disposition": _disposition(parts[-1]), "Content-Length": str(size),
                                      "Cache-Control": "no-store", "Content-Security-Policy": "sandbox"})



MEDIA = {".parquet": "application/vnd.apache.parquet", ".csv": "text/csv; charset=utf-8",
         ".jsonl": "application/x-ndjson", ".json": "application/json"}


def download_table(b: dict, table: str) -> StreamingResponse:
    if table not in p34.TABLES:
        raise HTTPException(404, f"table: one of {', '.join(p34.TABLES)}")
    p = _paths(b)[table]
    if p is None:
        links = _links(b)
        raise HTTPException(404, WORDS["table_link"].format(file=links[table]) if table in links
                            else WORDS["no_table"].format(table=table))
    try:
        fd = _open_file(_root(b), ["data"], p.name)
    except OSError:
        raise HTTPException(404, WORDS["no_table"].format(table=table)) from None
    size = os.fstat(fd).st_size
    name = f"{_slug(b)}-{table}{p.suffix}"
    return StreamingResponse(_stream(fd, size), media_type=MEDIA.get(p.suffix, "application/octet-stream"),
                             headers={"Content-Disposition": _disposition(name), "Content-Length": str(size),
                                      "Cache-Control": "no-store", "Content-Security-Policy": "sandbox"})


def _exports_dir(bid: str) -> str:
    from . import ram
    scratch = ram.scratch_dir(bid)
    if not scratch:
        raise HTTPException(409, WORDS["export"]["no_scratch"])
    d = os.path.realpath(scratch)
    try:
        for part in ("analyst", "exports"):
            d = os.path.join(d, part)
            if _is_link(d):
                raise HTTPException(409, WORDS["export"]["no_scratch"])
            os.makedirs(d, mode=0o700, exist_ok=True)
            if os.lstat(d).st_mode & 0o077:
                os.chmod(d, 0o700)
    except OSError:
        raise HTTPException(409, WORDS["export"]["no_scratch"]) from None
    return d


def _disk(where: str, need: int) -> tuple[str | None, dict | None]:
    from . import data_quota, disk_space, resources
    if not resources.guard_on():
        return None, None
    try:
        at = str(data_quota.machine_disk_path(where))
        disk = disk_space.usage(where)
    except OSError:
        return None, None
    th = resources.thresholds()
    warn = int(resources.disk_lines({"total": disk.total, "source": disk.source}, th)[0])
    left = disk.free - need
    if not resources.leaves_room(left, disk, th):
        if disk.source == disk_space.CONTAINER:
            return WORDS["export"]["disk_ws"].format(need=disk_space.fmt(need), free=disk_space.free_words(disk)), None
        return WORDS["export"]["disk"].format(need=_size(need), free=_size(disk.free)), None
    out = {"path": at, "warn_bytes": warn, "warn_pct": th["disk_warn_pct"]}
    if disk.source == disk_space.CONTAINER:
        out["own"] = {"free": int(disk.free), "total": int(disk.total)}
    return None, out


def _export_slot(b: dict, sp: dict) -> dict:
    p = sp["params"]
    d = _exports_dir(b["id"])
    sweep()
    ext = "csv" if p["format"] == "csv" else "parquet"
    sch = _schemas(b) or {}
    t = sch.get(p["table"]) or {}
    rows = t.get("rows") or 0
    share = min(1.0, (p.get("limit") or rows or 1) / rows) if rows else 1.0
    fo = t.get("footer")
    if fo and sp.get("out") and sum(fo["bytes"].values()):
        share *= min(1.0, sum(fo["bytes"].get(c, 0) for c in sp["out"]) / sum(fo["bytes"].values()))
    need = int((t.get("bytes") or 0) * (3 if ext == "csv" else 1) * share)
    why, disk = _disk(d, need)
    if why:
        raise HTTPException(409, why)
    token = secrets.token_urlsafe(18)
    return {"token": token, "path": os.path.join(d, f"analyst-{token}.{ext}"), "dir": d,
            "name": f"{_slug(b)}-{p['table']}.{ext}", "table": p["table"], "format": ext, "disk": disk}


def _export_done(job: Job, out: dict) -> dict:
    ex = job.export
    if out.get("file") and os.path.realpath(str(out["file"])) != os.path.realpath(ex["path"]):
        raise ValueError("the export was written elsewhere")
    st = os.lstat(ex["path"])
    if not stat.S_ISREG(st.st_mode) or (out.get("bytes") is not None and int(out["bytes"]) != st.st_size) or \
            (out.get("inode") is not None and int(out["inode"]) != st.st_ino):
        raise ValueError("the export file is not the one written")
    ent = {"bid": job.bid, "path": ex["path"], "inode": st.st_ino, "size": st.st_size, "at": time.time(),
           "name": ex["name"], "format": ex["format"], "rows": out.get("rows"), "table": ex["table"]}
    gone = []
    with _lock:
        _exports[ex["token"]] = ent
        mine = sorted((e["at"], t) for t, e in _exports.items() if e["bid"] == job.bid)
        for _at, t in mine[:-EXPORTS_KEPT]:
            gone.append(_exports.pop(t))
    for e in gone:
        _unlink(e["path"])
    return {"token": ex["token"]}


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def sweep(now: float | None = None) -> None:
    from . import ram
    now = now or time.time()
    with _lock:
        old = [t for t, e in _exports.items() if now - e["at"] > EXPORT_KEEP_S]
        gone = [_exports.pop(t) for t in old]
        keep = {e["path"] for e in _exports.values()} | {j.export["path"] for j in _jobs.values() if j.export}
    for e in gone:
        _unlink(e["path"])
    root = ram.scratch_root()
    try:
        bids = [e.name for e in os.scandir(root) if e.is_dir(follow_symlinks=False)]
    except OSError:
        return
    for bid in bids:
        d = os.path.join(root, bid, "analyst", "exports")
        if _is_link(os.path.join(root, bid, "analyst")) or _is_link(d):
            continue
        try:
            with os.scandir(d) as it:
                for f in it:
                    if f.name.startswith("analyst-") and f.is_file(follow_symlinks=False) and f.path not in keep:
                        _unlink(f.path)
        except OSError:
            continue


def export_file(b: dict, token: str) -> StreamingResponse:
    with _lock:
        e = _exports.get(token or "")
    if not e or e["bid"] != b["id"] or time.time() - e["at"] > EXPORT_KEEP_S:
        raise HTTPException(404, WORDS["export"]["gone"])
    from . import ram
    scratch = ram.scratch_dir(b["id"])
    try:
        fd = _open_file(os.path.realpath(scratch or "/nonexistent"), ["analyst", "exports"],
                        os.path.basename(e["path"]))
    except OSError:
        raise HTTPException(404, WORDS["export"]["gone"]) from None
    st = os.fstat(fd)
    if st.st_ino != e["inode"] or st.st_size != e["size"]:
        os.close(fd)
        raise HTTPException(404, WORDS["export"]["gone"])
    media = MEDIA[".csv"] if e["format"] == "csv" else MEDIA[".parquet"]
    return StreamingResponse(_stream(fd, st.st_size), media_type=media,
                             headers={"Content-Disposition": _disposition(e["name"]), "Content-Length": str(st.st_size),
                                      "Cache-Control": "no-store", "Content-Security-Policy": "sandbox"})


try:
    sweep()
except Exception:
    pass



def _md(v: Any) -> str:
    return str(v if v not in (None, "") else "—").replace("|", "\\|").replace("\n", " ")


def _stat_text(v: Any, derived: bool = False) -> str:
    if isinstance(v, float):
        if derived and v and not (v.is_integer() and abs(v) < 1e15):
            return f"{v:.10g}"
        return _plain(v)
    return _md(v)


def _share_text(share: Any, infinite: Any = None) -> str:
    f = _num(share)
    if f is None:
        txt = "—"
    else:
        txt = f"{100 * f:.1f}%"
        if txt == "100.0%" and f < 1:
            txt = ">99.9%"
        elif txt == "0.0%" and f > 0:
            txt = "<0.1%"
    inf = int(_num(infinite) or 0)
    return txt + (f" · {_exact(inf)} ±∞" if inf else "")


def dictionary_md(b: dict) -> str:
    from .labels import CLASS_WORDS
    sch = _schemas(b) or {}
    m = meanings(b)
    bid = b["id"]
    out = [f"# Data dictionary — “{b['name']}”", "",
           f"Business `{bid}` on the market `{b['market_id']}`, as of "
           f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}. Generated by Advanced Analytics (read only): "
           f"`GET $APP/api/businesses/{bid}/analyst/features?table=<table>` gives the same, live.", "",
           _bias()["biased"], ""]
    for n in p34.TABLES:
        t = sch.get(n)
        out.append(f"## {n}")
        if t is None:
            out += ["", WORDS["table_missing"].format(name=n), ""]
            continue
        fo = t["footer"]
        rows = t.get("rows")
        out += ["", f"`data/{t['path'].name}` — {t['format']}, "
                    f"{_n(rows, 'row', 'rows') if rows is not None else 'rows not counted yet'}, "
                    f"{_n(len(t['columns']), 'column', 'columns')}, {_size(t.get('bytes'))}"
                    + (f", {_n(fo['row_groups'], 'row group', 'row groups')}" if fo else "") + ".", ""]
        stats = None
        if n in ("menus", "current_menu", "sales", "catalog"):
            try:
                stats = _peek(b, spec(b, "describe", {"table": n, "rows": "history"}, sch), sch)
            except HTTPException:
                stats = None
        idx = _stats_index(stats)
        types = _types(b, n, t, idx)
        if stats is None:
            out += [WORDS["dictionary_unmeasured"].format(bid=bid, table=n), ""]
        out += ["| Column | Role | Type | Meaning | Source | Blank | Min | Median | Max | Mean |",
                "|---|---|---|---|---|---|---|---|---|---|"]
        for c in t["columns"]:
            kind = t["kinds"].get(c, "other")
            mm = meaning(m, c, n)
            fs = _footer_stats(fo, c) or {}
            s = idx.get(c) or {}
            blank = s.get("null_share")
            if blank is None and fs.get("nulls") is not None and rows:
                blank = fs["nulls"] / rows
            out.append(f"| `{_md(c)}` | {role(n, c, kind)} | {_md(types.get(c))} | {_md(mm['text'])} | "
                       f"{_md(mm['source_label'])} | {_share_text(blank, s.get('infinite'))} | "
                       f"{_stat_text(s.get('min', fs.get('min')))} | {_stat_text(s.get('p50'))} | "
                       f"{_stat_text(s.get('max', fs.get('max')))} | {_stat_text(s.get('mean'), True)} |")
        out.append("")
    out += ["## Outcome classes", "", "How a labelled row's outcome was obtained (`label_source`); a blank `profit` is "
                                      "an unknown outcome, never 0.", ""]
    out += [f"- `{k}` — {v}" for k, v in CLASS_WORDS.items()]
    out += ["", "## Where the meanings come from", ""]
    for s in meaning_sources(b, m):
        out.append(f"- {s['label']} (`{s['path']}`): " + (f"`GET $APP/api/businesses/{bid}/analyst/source?id={s['id']}`"
                                                         if s["found"] else WORDS["meanings"]["missing"]))
    out += ["", "## Files", ""]
    for t in tables_view(b, sch):
        out.append(f"- {t['label']}: " + (f"`{t['file']}` — {t['bytes_text']}, modified {t['modified_text']}"
                                          if t["present"] else t["text"]))
    out.append("")
    return _mask("\n".join(out))


def source_text(b: dict, sid: str) -> str:
    if sid not in SOURCE_IDS:
        raise HTTPException(404, f"id: one of {', '.join(SOURCE_IDS)}")
    got = _source_texts(b).get(sid)
    if not got:
        label, path, _tip = WORDS["meanings"]["sources"][sid]
        raise HTTPException(404, f"{label} ({path}) is {WORDS['meanings']['missing']}")
    text = got["text"][:SOURCE_MAX]
    if got.get("truncated") or len(got["text"]) > SOURCE_MAX:
        text += f"\n\n…(the first {SOURCE_MAX // 1000} KB)\n"
    return _mask(text)



DIALOG = {
    "title": "Analyze with your agent",
    "intro": ("Give this prompt to your own agent — Claude Code, Codex, ChatGPT or another. It connects to this app, "
              "studies how P34 works, reads the analyst guide and analyses this business's data for you, read only: "
              "what the data holds, its quality, whether today's menu looks like the history, and how the outcomes "
              "are spread. It never changes the business."),
    "variants_label": "Your agent", "prompt_label": "The prompt for your agent",
    "copy": "Copy", "copy_tip": "Copy this to your clipboard, then paste it into your agent",
    "copied": "Copied — paste it into your agent.",
    "copy_failed": ("The browser did not allow copying — the text is selected: press Ctrl+C (⌘C), or long-press to "
                    "copy."),
    "close": "Close", "close_tip": "Close this window",
    "does_title": "What your agent does",
    "does": [
        "Reads the tables, the statistics, the data dictionary and the raw files — through the app's read-only API, "
        "or the files themselves a few columns at a time.",
        "Reports to you: what the data holds, its gaps and contract breaks, whether today's menu looks like the "
        "history, how the outcomes are spread over time and sources.",
        "Never edits the business folder or the data, never starts a robot or a P34 fit, and asks you before "
        "anything that would change the business.",
        "Treats a blank profit as an unknown outcome — never 0 — and never judges P34 by a model trained on the "
        "labelled rows.",
    ],
    "security": ("The prompt holds your workspace link: it opens the whole workspace — share it only with your own "
                 "agent; if it leaks, revoke it in the HyperC console."),
    "links_title": "For your agent",
}


def guide_tables(b: dict) -> list[dict]:
    """The guide's table rows {name, present, file, format, rows_text, columns, features, bytes_text, row_groups} — its size and row groups too: an agent judges a table before it reads or downloads it."""
    return [{"name": t["name"], "present": t["present"], "file": t.get("file"), "format": t.get("format"),
             "rows_text": t.get("rows_text"), "columns": t.get("columns"), "features": t.get("features"),
             "bytes_text": t.get("bytes_text"), "row_groups": t.get("row_groups")}
            for t in tables_view(b, _schemas(b))]


def prompt_view(b: dict, request: Request) -> dict:
    """GET …/analyst/prompt: {title, intro, prompt, variants, does, security, links, mode, workspace_url, words} — market_setup.setup_prompt's shape."""
    from . import businesses, connect, prompts
    u = connect.links(request)
    bid = b["id"]
    guide = u["app_url"] + f"api/businesses/{bid}/{prompts.ANALYST_GUIDE}"
    prompt = prompts.analyst_prompt(workspace_url=u["workspace_url"], app_url=u["app_url"], folder=b["folder"],
                                    name=b["name"], description=businesses.summary(b), guide_url=guide,
                                    study=prompts.p34_study(prompts.p34_local_docs()))
    a = u["app_url"]
    rows = [("The analyst guide", f"api/businesses/{bid}/{prompts.ANALYST_GUIDE}",
             "The guide your agent follows to analyse this business — opens in a new tab"),
            ("The business's agent guide", f"api/businesses/{bid}/agent-guide",
             "The guide for managing this business (the robots, its questions, its settings)"),
            ("Every business here", "agent.md", "Every business of this app and its HTTP API, for your agent"),
            ("The data dictionary", f"api/businesses/{bid}/analyst/dictionary.md?inline=1",
             "Every column of every table with its meaning and statistics (Markdown)")]
    workspace = u["mode"] == "workspace"
    return {"title": DIALOG["title"], "intro": DIALOG["intro"], "prompt": prompt,
            "variants": prompts.analyst_variants(prompt, local=not workspace, folder=b["folder"]),
            "does": DIALOG["does"], "security": DIALOG["security"] if workspace else None,
            "links": [{"title": t, "url": a + p, "path": p, "tip": tip} for t, p, tip in rows],
            "mode": u["mode"], "workspace_url": u["workspace_url"], "words": DIALOG}


def guide_md(b: dict, request: Request) -> str:
    from . import businesses, config, connect, markets, prompts
    u = connect.links(request)
    app = u["app_url"].rstrip("/") if u["mode"] == "local" else None
    return prompts.analyst_guide_md(b, markets.get(b["market_id"]), businesses.summary(b), app=app, port=config.PORT,
                                    public_base=config.PUBLIC_BASE_URL, live=connect._live(b),
                                    tables=guide_tables(b))



def _refused(fn, *a, **k):
    try:
        return fn(*a, **k)
    except Refused as e:
        raise HTTPException(e.status, e.text) from None


@router.get("/api/businesses/{bid}/analyst")
def get_overview(bid: str):
    """The overview — instant: schemas, footers and SQL only."""
    return _json(overview(_biz(bid)))


@router.get("/api/businesses/{bid}/analyst/tools")
def get_tools(bid: str):
    """The tool catalogue the Tools view builds its forms from."""
    _biz(bid)
    return _json({"tools": TOOLS, "words": {"title": "Tools", "copy_api": WORDS["copy_api"],
                                            "copy_api_tip": WORDS["copy_api_tip"]}})


def _task_source(sch: dict) -> str:
    return "current_menu" if "current_menu" in sch else "menus"


@router.get("/api/businesses/{bid}/analyst/features")
async def get_features(bid: str, request: Request):
    """Every column of a table at once (role, type, meaning, footer); its statistics (describe over the history rows) when the job is ready — `state`/`stats_state` say how far it is."""
    b, q, sch = await _prepare(bid, request)
    table = (q.get("table") or "menus").strip()
    if table not in p34.TABLES:
        raise Bad(f"table: one of {', '.join(p34.TABLES)}.")
    if table not in sch:
        raise HTTPException(404, WORDS["no_table"].format(table=table))
    only = _columns(q, "columns", sch[table], table, most=max(1, len(sch[table]["columns"])))
    hist = _bool(q.get("hist"), True)
    sp = await asyncio.to_thread(spec, b, "describe", {"table": table, "rows": q.get("rows") or "history",
                                                      "hist_bins": q.get("hist_bins"), "seed": q.get("seed"),
                                                      "f": q.get("f")}, sch)
    got = await run(b, sp, sch, q, instant=True)

    def build() -> dict:
        stats = _fields(got)
        task = None
        if table == "menus" and "current_menu" not in sch:
            task = _peek(b, spec(b, "describe", {"table": "menus", "rows": "task"}, sch), sch)
        m = meanings(b)
        cols = columns_view(b, table, sch, m, stats, task)
        feats = _features(sch) if table in ("menus", "current_menu") else []
        doc = sum(1 for c in cols if c["role"] == "feature" and c["meaning"]["kind"] == "defined")
        nfeat = len([c for c in cols if c["role"] == "feature"]) if feats else 0
        if only:
            keep = set(only)
            cols = [c for c in cols if c["name"] in keep]
        if not hist:
            cols = [{**c, "stats": {k: v for k, v in c["stats"].items() if k != "hist"}} if isinstance(c.get("stats"),
                    dict) else c for c in cols]
        st = _state_fields(got, b, sp, "features")
        st["api"] = api_of(bid, "features", {**sp["params"], "columns": only, "hist": None if hist else False})
        st["curl"] = curl_of(st["api"])
        s = stats or {}
        task_from = s.get("task_source") if s.get("task_source") in ("current_menu", "menus") else _task_source(sch)
        words = {**features_words(sp["params"], table, task_from), "filters": _scope_words(sp["params"])}
        words["sampled"] = _sampled_words(s.get("sampled"), s.get("sample_rows"),
                                          _first(s.get("rows_matched"), s.get("rows_scanned")))
        return {**st, "stats_state": st["state"], "table": table, "tables": [n for n in p34.TABLES if n in sch],
                "rows_total": _first(sch[table].get("rows"), s.get("rows_total")), "columns": cols,
                "documented": doc, "features": nfeat,
                "sampled": s.get("sampled"), "sample_rows": s.get("sample_rows"),
                "rows_scanned": s.get("rows_scanned"), "task_source": _task_source(sch),
                **({k: s[k] for k in ("rows_matched", "no_task_rows") if k in s}),
                "words": words, "dictionary_api": f"api/businesses/{bid}/analyst/dictionary.md"}
    return _json(await asyncio.to_thread(build))


def _outcome_none(b: dict, sch: dict, table: str) -> str | None:
    why = WORDS["feature"]["outcome_why"]
    if table != "menus":
        reason = why["table"]
    elif "profit" not in sch["menus"]["columns"]:
        reason = why["profit"]
    elif (_measured(b["id"]).get("history") or {}).get("labeled_rows") == 0:
        reason = why["labelled"]
    else:
        return None
    return WORDS["feature"]["outcome_none"].format(why=reason)


def _tool_links(bid: str, table: str, col: str, kind: str) -> list[dict]:
    q = urllib.parse.quote
    base = f"#/b/{bid}/analyst?view=tools&table={q(table)}"
    out = [("values", f"&tool=values&x={q(col)}", "values")]
    if kind in ("num", "bool"):
        out = [("hist", f"&tool=hist&x={q(col)}", "hist"), ("series", f"&tool=series&x=T&y={q(col)}&agg=band",
                                                            "series"),
               *([("outcome", f"&tool=outcome&x={q(col)}", "outcome")] if table == "menus" else []), *out]
    tools = {t["id"]: t for t in TOOLS}
    return [{"label": tools[t]["label"], "href": base + rest, "tip": tools[t]["tip"]} for t, rest, _ in out]


@router.get("/api/businesses/{bid}/analyst/feature")
async def get_feature(bid: str, request: Request):
    """One column in depth (the `feature` tool) with its meaning and role."""
    b, q, sch = await _prepare(bid, request)
    sp = await asyncio.to_thread(spec, b, "feature", q, sch)
    got = await run(b, sp, sch, q)
    p, table = sp["params"], sp["table"]
    t = sch[table]
    kind = t["kinds"].get(p["x"], "other")
    r = role(table, p["x"], kind)
    roles = {x["id"]: x for x in WORDS["roles"]}
    m = await asyncio.to_thread(meanings, b)
    words = {**words_for("feature", p, b), "outcome_none": _outcome_none(b, sch, table),
             "task": WORDS["feature"]["task"],
             "task_tip": WORDS["feature"]["task_tip"].format(source=_task_source(sch)),
             "tools_label": WORDS["feature"]["tools"], "tools": _tool_links(bid, table, p["x"], kind)}
    d = (await asyncio.to_thread(_fields, got) or {}) if got["kind"] in ("ready", "stale") else {}
    st = d.get("stats") if isinstance(d.get("stats"), dict) else {}
    rows = [_num(st.get(k)) for k in ("count", "nulls", "infinite")]
    words["sampled"] = _sampled_words(d.get("sampled"), d.get("sample_rows"),
                                      sum(x or 0 for x in rows) if rows[0] is not None else None)
    ctype = await asyncio.to_thread(_types, b, table, t, {p["x"]: st} if st else {})
    add = {"column": p["x"], "table": table, "meaning": meaning(m, p["x"], table), "role": r,
           "role_label": roles[r]["label"], "role_tip": roles[r]["tip"], "type": ctype.get(p["x"]),
           "footer": _footer_stats(t["footer"], p["x"])}
    blk = await asyncio.to_thread(_block, b)
    if blk.get("horizon"):
        add["unsettled"] = blk
    replace = await asyncio.to_thread(_outcome_words, b, blk, table, p["x"], p, d, words, add)
    body = await asyncio.to_thread(_counted_body, d, replace) if replace else None
    if "task_source" not in d:
        add["task_source"] = _task_source(sch)
    return respond(got, b, sp, "feature", words, rename={"x": "column"}, add=add, body=body)


def _outcome_words(b: dict, blk: dict, table: str, x: str, params: dict, d: Any, words: dict,
                   add: dict) -> dict | None:
    if not blk.get("horizon"):
        return None
    words["unsettled_note"] = words["unsettled_bins"] = None
    try:
        d = d if isinstance(d, dict) else {}
        o = d.get("outcome")
        counted, state = _outcome_counted(o, blk)
        said: Any = counted
        out: dict[str, Any] = {"outcome": counted} if state and isinstance(counted, dict) else {}
        if not isinstance(o, dict) and state:
            split = d.get("outcome_split")
            state = _split_state(split, blk)
            known = _split_known(split, blk)
            if d.get("by_class") or known:
                said = {"per": _per_of(split if isinstance(split, dict) else d),
                        **({k: split.get(k) for k in ("settled", "unsettled")} if known else {})}
            if "outcome_split" in d:
                out["outcome_split"] = {**split, "counted": {"settled": "settled", "learned": "all"}[state]} \
                    if known else DROP
        elif "outcome_split" in d:
            out["outcome_split"] = DROP
        words["unsettled_note"] = _panel_note(b, blk, table, x, params, said, state)
        words["unsettled_bins"] = _bin_words(counted, state)
        if state == "settled" and "selection_tip" in words:
            words["selection_tip"] = WORDS["feature"]["selection_tip_settled"]
        if x == "T" and isinstance(counted, dict):
            add["outcome_unsettled"] = _bin_marks(counted.get("bins"), blk, b["id"])
        for k in ("by_class", "labelled_vs_none"):
            if f"{k}_settled" in d:
                if state == "settled":
                    out[k] = d[f"{k}_settled"]
                out[f"{k}_settled"] = DROP
        return out or None
    except Exception:
        return None


def _export_apis(bid: str, p: dict) -> dict:
    keep = {k: p.get(k) for k in ("table", "rows", "f", "columns", "sort", "desc")}
    return {"csv_api": api_of(bid, "export", {**keep, "format": "csv"}),
            "parquet_api": api_of(bid, "export", {**keep, "format": "parquet"})}


@router.get("/api/businesses/{bid}/analyst/rows")
async def get_rows(bid: str, request: Request):
    """Rows of a table: filtered, sorted, paged or sampled (the `rows` tool) — {columns, rows: [[…]], matched, total, …} — with the same query as an export."""
    b, q, sch = await _prepare(bid, request)
    sp = await asyncio.to_thread(spec, b, "rows", q, sch)
    got = await run(b, sp, sch, q)
    p = sp["params"]
    rw = WORDS["rows"]
    words = {**words_for("rows", p, b), "export_label": rw["export_label"], "export_tip": rw["export_tip"],
             "csv": rw["csv"], "csv_tip": rw["csv_tip"], "scopes": [{"id": s, "label": WORDS["scope"][s],
                                                                    "tip": WORDS["scope_tips"][s]} for s in SCOPES],
             "ops": WORDS["ops"], "seed": WORDS["seed"], "new_sample": WORDS["new_sample"]}
    d = _fields(got)
    if d is not None:
        words["matched"] = (rw["matched"].format(matched=_exact(d.get("matched")),
                                                 total=_n(d.get("total"), "row", "rows"),
                                                 match="matches" if _num(d.get("matched")) == 1 else "match")
                            if d.get("matched") != d.get("total") else
                            rw["matched_all"].format(total=_n(d.get("total"), "row", "rows")))
        if d.get("sampled") or p.get("sample"):
            words["sampled"] = rw["sampled"].format(n=_n(len(d.get("rows") or []), "matching row", "matching rows"),
                                                    seed=p.get("seed"))
        return _json({**d, **_state_fields(got, b, sp, "rows"), "words": words, "export": _export_apis(bid, p)})
    return _json({**_state_fields(got, b, sp, "rows"), "words": words, "export": _export_apis(bid, p)})


def _checks_fill(d: dict, bid: str) -> dict:
    def call(q: Any) -> Any:
        return f"api/businesses/{bid}/analyst/rows?{q}" if q and not str(q).startswith("api/") else q
    for c in d.get("checks") or []:
        if not isinstance(c, dict):
            continue
        c.setdefault("label", c.get("id"))
        c["tip"] = CHECKS.get(c.get("id"))
        c["state_label"] = WORDS["checks"]["states"].get(c.get("state"), c.get("state"))
        c["rows_api"] = call(c.get("rows_api"))
        if isinstance(c.get("example_rows"), list):
            c["example_rows"] = [call(q) for q in c["example_rows"]]
    return d


async def _checks(bid: str, request: Request) -> Response:
    b, q, sch = await _prepare(bid, request)
    sp = await asyncio.to_thread(spec, b, "checks", q, sch)
    got = await run(b, sp, sch, q)
    words = {**words_for("checks", sp["params"], b), **{k: WORDS["checks"][k] for k in ("title", "intro", "states",
                                                                                          "rows", "rows_tip")}}
    d = _fields(got)
    st = _state_fields(got, b, sp, "checks")
    return _json({**_checks_fill(d, bid), **st, "words": words} if d is not None else {**st, "words": words})


@router.get("/api/businesses/{bid}/analyst/checks")
async def get_checks(bid: str, request: Request):
    """The data checks (one narrow pass over the contract columns): each {id, label, state, n, text, examples, rows_api}."""
    return await _checks(bid, request)


@router.get("/api/businesses/{bid}/analyst/tool/{tool}")
async def get_tool(bid: str, tool: str, request: Request):
    """One tool of TOOLS (hist, scatter, corr, groupby, series, values, skew, outcome, checks)."""
    if tool not in TOOL_IDS:
        raise HTTPException(404, f"unknown tool {tool} — one of {', '.join(TOOL_IDS)}")
    if tool == "checks":
        return await _checks(bid, request)
    b, q, sch = await _prepare(bid, request)
    if tool == "outcome":
        sp = await asyncio.to_thread(spec, b, "outcome", {**q, "table": "menus"}, sch)
        got = await run(b, sp, sch, q)
        words = {**words_for("outcome", sp["params"], b), "outcome_none": _outcome_none(b, sch, "menus")}
        blk = await asyncio.to_thread(_block, b)
        add: dict[str, Any] = {"unsettled": blk} if blk.get("horizon") else {}
        d = await asyncio.to_thread(_fields, got) if got["kind"] in ("ready", "stale") else None
        replace = await asyncio.to_thread(_outcome_words, b, blk, "menus", sp["params"].get("x"), sp["params"], d,
                                          words, add)
        body = await asyncio.to_thread(_counted_body, d, replace) if replace else None
        return respond(got, b, sp, "tool/outcome", words, add=add, body=body)
    sp = await asyncio.to_thread(spec, b, tool, q, sch)
    got = await run(b, sp, sch, q)
    p = sp["params"]
    words, add = words_for(tool, p, b), None
    if got["kind"] in ("ready", "stale") and (tool == "groupby" or _on_outcomes(tool, p)):
        d = await asyncio.to_thread(_fields, got)
        lab = _labelled(tool, p, d) if _on_outcomes(tool, p) else None
        if lab is not None:
            words["labelled_text"] = _labelled_words(lab)
            if not isinstance((d or {}).get("labelled"), dict):
                add = {"labelled": lab}
        if tool == "groupby":
            words["note"] = _binned_note(p, d, sch[sp["table"]])
    if tool == "skew" and got["kind"] in ("ready", "stale") and p.get("ref") == "learned":
        extra = _learned_note(await asyncio.to_thread(_fields, got))
        if extra:
            words["note"] = f"{words['note']} {extra}" if words.get("note") else extra
    return respond(got, b, sp, f"tool/{tool}", words, add=add)


def _binned_note(p: dict, d: dict | None, t: dict) -> str | None:
    by = p.get("by") or []
    groups = [g for g in (d or {}).get("groups") or [] if isinstance(g, dict) and isinstance(g.get("key"), list)]
    binned = [c for i, c in enumerate(by) if c not in ("key", "menu") and t["kinds"].get(c) in ("num", "bool", "time")
              and any(len(g["key"]) > i and isinstance(g["key"][i], str) and g["key"][i] not in ("inf", "-inf")
                      for g in groups)]
    if not binned:
        return None
    return NOTE_BINNED.format(columns=" and ".join(binned), have="has" if len(binned) == 1 else "have")


def _cycles(b: dict) -> list[dict]:
    from . import menus
    rows = db.q("SELECT * FROM menus WHERE business_id=? ORDER BY seq DESC LIMIT 200", (b["id"],))
    out = []
    for m in reversed(rows):
        d = menus._dec(m)
        c = d.get("counts") or {}
        out.append({"seq": d["seq"], "id": d["id"], "status": d["status"],
                    "label": menus._label(d, menus.assembly_hold(d, b)), "created_at": d["created_at"],
                    "closed_at": d.get("closed_at"), "rows": c.get("rows"), "keys": c.get("keys"),
                    "excluded_keys": c.get("excluded_keys"), "fit_id": d.get("fit_id"), "trade_id": d.get("trade_id")})
    return out


@router.get("/api/businesses/{bid}/analyst/menus")
async def get_menus(bid: str, request: Request):
    """Per historical menu: the profile at once (SQL), the exact figures of the `menus` tool when ready, and the app's own menu cycles."""
    from . import profile
    b, q, sch = await _prepare(bid, request)
    w = WORDS["menus"]

    def instant() -> dict:
        t = profile.totals(bid)
        blk = _block(b)
        hz = bool(blk.get("horizon"))
        pts = list(reversed(profile.menus(bid, 2000, 0, blk=blk)))
        return {"profile": {"points": pts, "as_of": t.get("at")} if t and pts else None, "cycles": _cycles(b),
                **({"unsettled": blk} if hz else {}), "explore": f"#/b/{bid}/history_menus?hmenu=",
                "words": {k: v for k, v in w.items() if k not in ("lag_one", "filtered")} | {"filtered": None,
                                                                                         "filters": []} | {
                    "profile_label": w["profile"].format(ago=_ago(t.get("at"))) if t else w["profile_none"],
                    **_lag_words(b, w), **({"unsettled_column": UNSETTLED_WORDS["column"]} if hz else {}),
                    "parts": profile.PARTS, "classes": _class_words(),
                    "per": _per_words(), "per_tip": WORDS["per_tip"], **_bias()}}
    base = await asyncio.to_thread(instant)
    if "menus" not in sch:
        return _json({"state": "ready", "stats": None, **base})
    sp = await asyncio.to_thread(spec, b, "menus", q, sch)
    base["words"]["per_label"] = WORDS["per"][sp["params"]["per"]]
    filters = base["words"]["filters"] = _scope_words(sp["params"])
    if sp["params"]["f"]:
        base["profile"] = None
        base["words"]["profile_label"] = w["profile_filtered"]
        base["words"]["filtered"] = w["filtered"].format(filters=" · ".join(filters))
    got = await run(b, sp, sch, q, instant=True)
    d = _fields(got)

    def marks() -> None:
        try:
            blk = base.get("unsettled")
            if d is not None:
                _marked(d.get("menus"), blk, bid)
            said = _menus_counted(d, base.get("profile"), blk)
            if said:
                base["labelled"], base["words"]["labelled_text"] = said
        except Exception:
            pass
    await asyncio.to_thread(marks)
    return _json({**_state_fields(got, b, sp, "menus"), "stats": d, **base})


@router.get("/api/businesses/{bid}/analyst/sales")
async def get_sales(bid: str, request: Request):
    """The sales lanes and the outcome lanes (the `lanes` tool)."""
    b, q, sch = await _prepare(bid, request)
    sp = await asyncio.to_thread(spec, b, "lanes", q, sch)
    got = await run(b, sp, sch, q)
    s = WORDS["sales"]
    words = {**words_for("lanes", sp["params"], b), **{k: v for k, v in s.items() if k != "lag_one"},
             **await asyncio.to_thread(_lag_words, b, s)}
    from . import profile
    profitability = await asyncio.to_thread(profile.profitability, bid, b)
    blk = profitability.get("unsettled") if isinstance(profitability.get("unsettled"), dict) else \
        await asyncio.to_thread(_block, b)
    add: dict[str, Any] = {"profitability": profitability, **({"unsettled": blk} if blk.get("horizon") else {})}
    d = await asyncio.to_thread(_fields, got) if got["kind"] in ("ready", "stale") else None
    replace = await asyncio.to_thread(_lanes_words, b, blk, (d or {}).get("labels"), words, add)
    body = await asyncio.to_thread(_counted_body, d, replace) if replace else None
    return respond(got, b, sp, "sales", words, add=add, body=body)


def _lanes_words(b: dict, blk: dict, lab: Any, words: dict, add: dict) -> dict | None:
    if not blk.get("horizon"):
        return None
    words["unsettled_lanes"] = words["unsettled_lane_column"] = None
    try:
        counted, state = _labels_counted(lab, blk)
        words["unsettled_lanes"] = _lanes_note(b, blk, counted, state)
        words["unsettled_lane_column"] = _lane_column(b, blk, counted, state)
        if blk.get("horizon") and isinstance(counted, dict):
            add["outcome_series_unsettled"] = _series_marks(counted.get("series"), blk, b["id"])
        return {"labels": counted} if state and isinstance(counted, dict) else None
    except Exception:
        return None


def _item_found(d: dict) -> bool:
    for part in (d.get(k) for k in ("menus", "current", "sales", "catalog")):
        if isinstance(part, dict) and (part.get("total") or part.get("rows")):
            return True
    return False


def _menu_of(d: dict) -> str | None:
    """The key's menu from the item answer's option rows ({columns, rows: [[…]]})."""
    from .history_menus import menu_text
    part = d.get("menus") if isinstance(d.get("menus"), dict) else None
    if not part:
        return None
    cols, rows = part.get("columns") or [], part.get("rows") or []
    if "menu" not in cols or not rows:
        return None
    v = rows[0][cols.index("menu")] if isinstance(rows[0], list) else rows[0].get("menu")
    return menu_text(v) if v is not None else None


@router.get("/api/businesses/{bid}/analyst/item")
async def get_item(bid: str, request: Request):
    from . import history_menus
    b, q, sch = await _prepare(bid, request)
    sp = await asyncio.to_thread(spec, b, "item", q, sch)
    got = await run(b, sp, sch, q)
    key = sp["params"]["key"]
    wi = WORDS["item"]
    words = {**words_for("item", sp["params"], b), **{k: v for k, v in wi.items() if k not in ("group_tip_none",
                                                                                                "not_found")},
             "group_tip": wi["group_tip"].format(column=sp["params"]["group"]) if sp["params"].get("group")
             else wi["group_tip_none"]}
    d = _fields(got)
    st = _state_fields(got, b, sp, "item")
    if d is None:
        return _json({**st, "words": words})
    found = _item_found(d)
    words["not_found"] = None if found else wi["not_found"]
    for g in d.get("groups") or []:
        if isinstance(g, dict) and g.get("column") is not None:
            g["tip"] = wi["group_tip"].format(column=g["column"])
    preds = await asyncio.to_thread(history_menus._predictions, bid, [key])
    mid = _menu_of(d)
    line = await asyncio.to_thread(_line_of_item, b, key, mid)
    return _json({**d, **st, **line, "words": words, "task_source": _task_source(sch), "found": found,
                  "predictions": [{k: x.get(k) for k in ("fit", "fit_label", "qty", "profit")}
                                  for x in preds.get(key) or []],
                  "history_link": f"#/b/{bid}/history_menus?hmenu={urllib.parse.quote(mid, safe='')}"
                  if mid and mid != "0" else None})


def _line_hits(b: dict, qtext: str, limit: int, seen: set) -> list[dict]:
    out: list[dict] = []
    try:
        from . import line_view
        if not line_view.grouped(b):
            return out
        for table in ("current_menu", "menus"):
            for hit in line_view.search(b, table, qtext, most=limit):
                if hit["key"] in seen or len(out) >= limit:
                    continue
                seen.add(hit["key"])
                m = hit.get("match") or {}
                out.append({"key": hit["key"], "title": m.get("title") or m.get("venue_item_id"),
                            "menu": "0" if table == "current_menu" else hit.get("menu"), "T": None,
                            "source": "current" if table == "current_menu" else "line"})
    except Exception:
        return out
    return out


def _line_of_item(b: dict, key: str, mid: str | None) -> dict:
    try:
        from . import line_view
        if not line_view.grouped(b):
            return {}
        table = "current_menu" if (mid in (None, "0") and line_view.menu_of(key) == "0") else "menus"
        ln = line_view.resolve(b, table, [key]).get(key)
        line_id = (ln or {}).get("line") or line_view.line_of(key)
        menus = line_view.menus_of_line(b, line_id) if line_id else []
        hist = [{**m, "link": f"#/b/{b['id']}/history_menus?hmenu={urllib.parse.quote(m['menu'], safe='')}"}
                for m in menus]
        return {"line": ln, "line_menus": hist,
                "lines": {**(line_view.trace_view(b) or {}), "words": {
                    **line_view.view_words(), "on_menus": line_view.WORDS["on_menus"].format(n=len(hist))}}}
    except Exception:
        return {}


_cat_slots = threading.BoundedSemaphore(CATALOG_SLOTS)
_cat_cache: "collections.OrderedDict[tuple, tuple]" = collections.OrderedDict()


class _Busy(Exception):
    """The catalogue search's slots stayed taken: the picker answers `busy` and asks again."""


def _catalog_search(path: pathlib.Path, fmt: str, qtext: str, limit: int) -> tuple[list[str], list[dict], bool]:
    ck = (str(path), p34.file_sig(path), qtext.casefold(), limit)
    with _lock:
        hit = _cat_cache.get(ck)
        if hit is not None:
            _cat_cache.move_to_end(ck)
            return hit
    if not _cat_slots.acquire(timeout=5):
        raise _Busy()
    try:
        if fmt == "parquet":
            res = _catalog_scan(path, qtext, limit)
        else:
            cols, page, total = p34.table_page(path, 0, limit + 1, q=qtext)
            res = (cols, page.to_dict("records") if len(page) else [], total > limit)
    finally:
        _cat_slots.release()
    with _lock:
        _cat_cache[ck] = res
        while len(_cat_cache) > CATALOG_KEPT:
            _cat_cache.popitem(last=False)
    return res


def _catalog_scan(path: pathlib.Path, qtext: str, limit: int) -> tuple[list[str], list[dict], bool]:
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    from .menu_items import _TITLE_NAMES, _pick
    with _open_regular(path) as fh:
        pf = pq.ParquetFile(fh, pre_buffer=False)
        schema = pf.schema_arrow
        names = list(schema.names)
        texts = [f.name for f in schema if _kind_of(f.type) == "text"]
        tcol = _pick(names, _TITLE_NAMES, ("title", "name"))
        want = [c for c in dict.fromkeys(("key", tcol)) if c and c in names]
        recs: list[dict] = []
        found = 0
        for g in range(pf.num_row_groups):
            hit = np.zeros(pf.metadata.row_group(g).num_rows, dtype=bool)
            for c in texts:
                off = 0
                for batch in pf.iter_batches(batch_size=65_536, row_groups=[g], columns=[c], use_threads=False):
                    col = batch.column(0)
                    try:
                        if not (pa.types.is_string(col.type) or pa.types.is_large_string(col.type)):
                            col = col.cast(pa.string())
                        m = pc.fill_null(pc.match_substring(col, qtext, ignore_case=True), False)
                        hit[off:off + len(col)] |= m.to_numpy(zero_copy_only=False)
                    except (pa.ArrowInvalid, pa.ArrowNotImplementedError, pa.ArrowTypeError):
                        pass
                    off += len(col)
            idx = np.flatnonzero(hit)
            take = idx[:max(0, limit + 1 - len(recs))]
            if take.size and want:
                rows: list[dict] = [{} for _ in take]
                for c in want:
                    got: list = []
                    off = 0
                    for batch in pf.iter_batches(batch_size=65_536, row_groups=[g], columns=[c], use_threads=False):
                        k = len(batch)
                        sel = take[(take >= off) & (take < off + k)] - off
                        if sel.size:
                            got += batch.column(0).take(pa.array(sel)).to_pylist()
                        off += k
                        if off > take[-1]:
                            break
                    for r, v in zip(rows, got):
                        r[c] = v
                recs += rows
            found += len(idx)
            if found > limit:
                break
    return names, recs, found > limit


def _keys_in_app(b: dict, sch: dict, qtext: str, limit: int) -> dict | None:
    from . import history_menus, profile
    from .menu_items import _TITLE_NAMES, _pick, catalog_lookup
    items: list[dict] = []
    more = False
    if not qtext:
        cur = sch.get("current_menu")
        if cur and cur["format"] in ("parquet", "csv"):
            _cols, page, _total = p34.table_page(cur["path"], 0, limit * 20)
            keys = list(dict.fromkeys(history_menus.menu_text(k) for k in page["key"])) if "key" in page else []
            more = len(keys) > limit
            items = [{"key": k, "menu": "0", "T": 0, "source": "current"} for k in keys[:limit]]
        elif sch.get("menus") and sch["menus"]["format"] in ("parquet", "csv"):
            top = profile.menus(b["id"], 1, 0)
            if top:
                f = history_menus.menu_rows(sch["menus"]["path"], str(top[0]["menu"]), most=limit * 50)["frame"]
                keys = list(dict.fromkeys(history_menus.menu_text(k) for k in f["key"])) if "key" in f else []
                more = len(keys) > limit
                items = [{"key": k, "menu": str(top[0]["menu"]), "T": top[0]["T"], "source": "menus"}
                         for k in keys[:limit]]
    else:
        cat = sch.get("catalog")
        if not cat or cat["format"] not in ("parquet", "csv"):
            hits = _line_hits(b, qtext, limit, set())
            return {"items": hits, "more": False} if hits else None
        cols, recs, more = _catalog_search(cat["path"], cat["format"], qtext, limit)
        tcol = _pick(cols, _TITLE_NAMES, ("title", "name"))
        items = [{"key": history_menus.menu_text(r.get("key")), "title": r.get(tcol) if tcol else None, "menu": None,
                  "T": None, "source": "catalog"} for r in recs[:limit] if r.get("key") is not None]
    if qtext and len(items) < limit:
        items += _line_hits(b, qtext, limit - len(items), {i["key"] for i in items})
    from . import secretscan
    want = [i["key"] for i in items if not i.get("title")]
    cat = sch.get("catalog")
    titles = catalog_lookup(b["folder"], want) if want and cat and cat["format"] in ("parquet", "csv") else {}
    vals = secretscan.own_values() if items else []
    for i in items:
        i.setdefault("title", None)
        if not i["title"]:
            i["title"] = (titles.get(i["key"]) or {}).get("title")
        i["title"] = _cut_masked(str(i["title"]), 200, vals) if i["title"] is not None else None
    return {"items": items, "more": more}


@router.get("/api/businesses/{bid}/analyst/items")
async def get_items(bid: str, request: Request):
    b, q, sch = await _prepare(bid, request)
    qtext = (q.get("q") or "").strip()[:100]
    limit = _int(q.get("limit"), 20, 1, 50)
    wi, pk = WORDS["item"], WORDS["picker"]
    menus_search = _bool(q.get("menus")) or "catalog" not in sch
    words = {**wi["search"], "sources": WORDS["items"], "search_menus": wi["search_menus"],
             "search_menus_tip": wi["search_menus_tip"], "current_first": wi["current_first"],
             "title": pk["title"], "intro": pk["intro"], "menus_button": wi["search_menus"],
             "menus_tip": wi["search_menus_tip"],
             "empty": pk["empty"]["current" if not qtext else "menus" if menus_search else "catalog"]}
    api = api_of(bid, "items", {"q": qtext, "limit": limit, "menus": True if _bool(q.get("menus")) else None})
    if not qtext or (not menus_search and len(qtext) >= 2):
        try:
            got = await asyncio.to_thread(_keys_in_app, b, sch, qtext, limit)
        except _Busy:
            return _json({"state": "busy", "tool": "keys", "message": WORDS["busy"], "retry_ms": RETRY_MS,
                          "api": api, "curl": curl_of(api), "words": words})
        if got is not None:
            return _json({"state": "ready", "tool": "keys", **got, "api": api, "curl": curl_of(api), "words": words})
        menus_search = True
        words["empty"] = pk["empty"]["menus"]
    if len(qtext) < (3 if menus_search else 2):
        return _json({"state": "ready", "tool": "keys", "items": [], "more": False, "api": api, "curl": curl_of(api),
                      "words": {**words, "note": WORDS["item"]["short"].format(n=3 if menus_search else 2)}})
    sp = await asyncio.to_thread(spec, b, "keys", {"q": qtext, "limit": limit}, sch)
    got = await run(b, sp, sch, q)
    return respond(got, b, sp, "items", words, add={"api": api, "curl": curl_of(api)})


@router.get("/api/businesses/{bid}/analyst/raw")
def get_raw(bid: str, path: str = "", sort: str = "name", desc: str = "", offset: str = "0", limit: str = ""):
    """One folder of data/raw: subfolders with their totals, files with their kind — stat only."""
    b = _biz(bid)
    return _json(_refused(raw_listing, b, path, sort=sort, desc=_bool(desc), offset=_int(offset, 0, 0, 10 ** 9),
                          limit=_int(limit, RAW_LIMIT_DEFAULT, 1, RAW_LIMIT_MAX)))


@router.get("/api/businesses/{bid}/analyst/raw/preview")
def get_raw_preview(bid: str, path: str = ""):
    return _json(_refused(raw_preview, _biz(bid), path))


@router.get("/api/businesses/{bid}/analyst/raw/file")
def get_raw_file(bid: str, path: str = ""):
    return _refused(raw_file, _biz(bid), path)


@router.get("/api/businesses/{bid}/analyst/download/{table}")
def get_download(bid: str, table: str):
    """A table's file exactly as it is in data/."""
    return download_table(_biz(bid), table)


@router.get("/api/businesses/{bid}/analyst/export")
async def get_export(bid: str, request: Request):
    """An export job (CSV or parquet of the matching rows): ready → {rows, bytes, name, url}."""
    b, q, sch = await _prepare(bid, request)
    sp = await asyncio.to_thread(spec, b, "export", q, sch)
    got = await run(b, sp, sch, q)
    w = WORDS["export"]
    words = {**words_for("export", sp["params"], b), "download": w["download"], "download_tip": w["download_tip"]}
    st = _state_fields(got, b, sp, "export")
    d = _fields(got)
    if d is None:
        return _json({**st, "words": words})
    tok = got["entry"].meta.get("token")
    with _lock:
        e = dict(_exports.get(tok) or {})
    rows = e.get("rows", d.get("rows"))
    matched = d.get("matched") if _num(d.get("matched")) is not None else None
    cut = bool(matched is not None and _num(rows) is not None and rows < matched)
    capped = cut and not (sp["params"].get("limit") and sp["params"]["limit"] < matched)
    words["ready"] = (w["ready_capped" if capped else "ready_cut"] if cut else w["ready"]).format(
        rows=_n(rows, "row", "rows"), size=_size(e.get("size")), matched=_exact(matched), most=_exact(EXPORT_ROWS_MAX))
    return _json({**st, "rows": rows, "matched": matched, "cut": cut, "capped": capped, "bytes": e.get("size"),
                  "bytes_text": _size(e.get("size")), "name": e.get("name"), "format": e.get("format"),
                  "sampled": d.get("sampled"), "url": f"api/businesses/{bid}/analyst/export/file?id={tok}",
                  "words": words})


@router.get("/api/businesses/{bid}/analyst/export/file")
def get_export_file(bid: str, id: str = ""):
    """An export's file (kept an hour)."""
    return export_file(_biz(bid), id)


@router.get("/api/businesses/{bid}/analyst/dictionary.md")
def get_dictionary(bid: str, inline: str = ""):
    """The data dictionary as Markdown — an attachment unless `inline=1`."""
    b = _biz(bid)
    headers = {"Cache-Control": "no-store"}
    if not _bool(inline):
        headers["Content-Disposition"] = _disposition(WORDS["dictionary_name"].format(slug=_slug(b)))
    return Response(dictionary_md(b), media_type="text/markdown; charset=utf-8", headers=headers)


@router.get("/api/businesses/{bid}/analyst/source")
def get_source(bid: str, id: str = ""):
    return Response(source_text(_biz(bid), id), media_type="text/markdown; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


@router.get("/api/businesses/{bid}/analyst/prompt")
def get_prompt(bid: str, request: Request):
    return _json(prompt_view(_biz(bid), request))


@router.get("/api/businesses/{bid}/analyst/guide")
def get_guide(bid: str, request: Request):
    """The analyst guide (Markdown, no-store): served only, never written into the folder."""
    from .connect import _markdown
    return _markdown(guide_md(_biz(bid), request))
