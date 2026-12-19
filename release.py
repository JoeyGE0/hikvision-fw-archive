#!/usr/bin/env python3
"""Generate README and create releases for Hikvision firmware archive."""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from common import (
    HIKVISION_MODEL_PATTERN,
    index_alias_keys,
    load_json,
    normalize_product_model,
    parse_version,
)

GITHUB_REPO = 'JoeyGE0/hikvision-fw-archive'
ARCHIVE_RELEASES_URL = f'https://github.com/{GITHUB_REPO}/releases'
LICENSE_URL = 'https://www.hikvision.com/en/policies/materials-license-agreement/'
# GitHub rejects any blob at 100 MiB. Leave headroom so the next scrape still pushes.
GITHUB_MAX_BLOB_BYTES = 100 * 1024 * 1024
INDEX_PUBLISH_BUDGET_BYTES = 90 * 1024 * 1024
# Home Assistant rebuilds these from notes / download_url / its own constants.
_DERIVED_INDEX_FIELDS = ('license_url', 'archive_url', 'notes_pdf_url', 'release_page_url')
# Keep README table cells readable; full applied_to stays in JSON for indexing.
_README_APPLIED_TO_DISPLAY_LIMIT = 8

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


def generate_readme() -> str:
    """Generate README content from JSON data."""
    devices = load_json('devices.json')
    firmwares_live = load_json('firmwares_live.json')
    firmwares_manual = load_json('firmwares_manual.json')
    firmware_info = load_json('firmware_info.json')
    status = load_json('status.json')
    if not status:
        status = {
            'status': 'unknown',
            'last_run': 'Never',
            'firmwares_found': 0,
            'new_firmwares': 0,
            'test_mode': False,
            'errors': []
        }
    
    # Merge manual firmwares into live firmwares
    all_firmwares = {**firmwares_live, **firmwares_manual}
    
    # Group firmwares by device
    device_firmwares = defaultdict(list)
    device_info_map = {}  # Map device_id to device info (from devices.json or firmware data)
    
    for firmware_key, firmware_data in all_firmwares.items():
        device_id = firmware_data.get('device_id')
        if device_id:
            device_firmwares[device_id].append(firmware_data)
            # Store device info from firmware if not in devices.json
            if device_id not in device_info_map:
                device_info_map[device_id] = {
                    'model': firmware_data.get('model', 'Unknown'),
                    'hardware_version': firmware_data.get('hardware_version', '')
                }
    
    # Also add devices from devices.json
    for device_id, device_info in devices.items():
        device_id_int = int(device_id) if device_id.isdigit() else None
        if device_id_int and device_id_int not in device_info_map:
            device_info_map[device_id_int] = device_info

    # Shared H13 (etc.) packages are stored under one primary model. Fold those
    # rows into existing README sections whose model appears in applied_to, so
    # secondary SKUs (e.g. DS-2CD2387G3…) show the same versions as the index.
    indexed_by_model: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for firmware_data in all_firmwares.values():
        if not isinstance(firmware_data, dict):
            continue
        if not firmware_data.get('version') or not firmware_data.get('download_url'):
            continue
        for model_key in index_models_for_firmware(firmware_data):
            indexed_by_model[model_key].append(firmware_data)

    for device_id, firmwares in list(device_firmwares.items()):
        section_model = normalize_product_model(
            (device_info_map.get(device_id) or {}).get('model', '')
        )
        if not section_model:
            continue
        extras = indexed_by_model.get(section_model) or []
        if not extras:
            continue
        seen = {
            (
                (fw.get('version') or '').strip(),
                (fw.get('filename') or '').strip(),
                (fw.get('download_url') or '').strip(),
            )
            for fw in firmwares
        }
        for fw in extras:
            key = (
                (fw.get('version') or '').strip(),
                (fw.get('filename') or '').strip(),
                (fw.get('download_url') or '').strip(),
            )
            if key in seen:
                continue
            firmwares.append(fw)
            seen.add(key)
    
    # Load readme header
    readme_header = Path('readme_header.md').read_text(encoding='utf-8')
    
    # Generate status section
    status_text = status.get('status', 'unknown')
    last_run = status.get('last_run', 'Never')
    firmwares_found = status.get('firmwares_found', 0)
    new_firmwares = status.get('new_firmwares', 0)
    test_mode = status.get('test_mode', False)
    scraper_mode = status.get('scraper_mode', 'http')
    catalog_fetch = status.get('catalog_fetch', 'unknown')
    catalog_entries = status.get('catalog_entries', 0)
    errors = status.get('errors', [])
    
    # Format status with emoji
    status_emoji = {
        'success': '✅',
        'error': '❌',
        'no_new_firmwares': '⚠️',
        'running': '🔄',
        'unknown': '❓'
    }.get(status_text, '❓')
    
    # Format last run time
    if last_run and last_run != 'Never':
        try:
            from datetime import datetime
            dt = datetime.fromisoformat(last_run.replace('Z', '+00:00'))
            last_run = dt.strftime('%Y-%m-%d %H:%M:%S UTC')
        except:
            pass
    
    # Format errors
    errors_text = ''
    if errors:
        errors_text = '\n\n**Recent Errors:**\n'
        for error in errors[-5:]:  # Show last 5 errors
            errors_text += f"- ⚠️ {error}\n"
    
    # Replace status placeholders
    readme_header = readme_header.replace('{{STATUS}}', f'{status_emoji} {status_text.upper()}')
    readme_header = readme_header.replace('{{LAST_RUN}}', last_run)
    readme_header = readme_header.replace('{{FIRMWARES_FOUND}}', str(firmwares_found))
    readme_header = readme_header.replace('{{NEW_FIRMWARES}}', str(new_firmwares))
    readme_header = readme_header.replace('{{TEST_MODE}}', '🧪 Enabled' if test_mode else 'Disabled')
    readme_header = readme_header.replace('{{SCRAPER_MODE}}', scraper_mode.upper())
    readme_header = readme_header.replace('{{CATALOG_FETCH}}', str(catalog_fetch))
    readme_header = readme_header.replace('{{CATALOG_ENTRIES}}', str(catalog_entries))
    readme_header = readme_header.replace('{{ERRORS}}', errors_text)
    
    # Generate firmware list
    firmware_sections = []
    total_count = 0
    
    # Sort device IDs by model name
    sorted_device_ids = sorted(
        device_firmwares.keys(),
        key=lambda did: (
            device_info_map.get(did, {}).get('model', ''),
            device_info_map.get(did, {}).get('hardware_version', '')
        )
    )
    
    for device_id in sorted_device_ids:
        device_info = device_info_map.get(device_id, {})
        model = device_info.get('model', 'Unknown')
        hardware_version = device_info.get('hardware_version', '')
        
        firmwares = device_firmwares[device_id]
        
        # Sort firmwares by date (descending), then version (descending)
        firmwares.sort(
            key=lambda f: (
                f.get('date', ''),
                parse_version(f.get('version', ''))
            ),
            reverse=True
        )
        
        # Create collapsible section using HTML details/summary for better organization
        # This allows thousands of firmwares to be organized in dropdowns
        section = f"\n<details>\n<summary><h2>{model}"
        if hardware_version:
            section += f" - {hardware_version}"
        section += f" ({len(firmwares)} firmwares)</h2></summary>\n\n"
        
        # Create table with supported models column
        section += "| Version | Supported Models | Date | Download | Notes |\n"
        section += "| ------- | ---------------- | ---- | -------- | ----- |\n"
        
        for firmware in firmwares:
            version = firmware.get('version', '')
            date = firmware.get('date', '')
            download_url = firmware.get('download_url', '')
            filename = firmware.get('filename', '')
            supported_models = firmware.get('supported_models', [])
            is_beta = firmware.get('is_beta', False)
            
            # Format download link - prefer download_url from JSON (stable) over building latest URL
            github_repo = "JoeyGE0/hikvision-fw-archive"
            if download_url:
                # Use the download_url from JSON (should be stable release URL or Hikvision URL)
                firmware_download_url = download_url
                # Check if it's a GitHub release URL to determine link style
                if 'github.com' in download_url and '/releases/download/' in download_url:
                    download_link = f"[📥 Download]({firmware_download_url})"
                elif 'github.com' in download_url:
                    # Fallback for any other GitHub URL format
                    download_link = f"[📥 Download]({firmware_download_url})"
                else:
                    # Hikvision or other external URL
                    download_link = f"[🔗 Link]({firmware_download_url})"
            elif filename:
                # No download_url but have filename - build latest URL as last resort
                firmware_download_url = f"https://github.com/{github_repo}/releases/latest/download/{filename}"
                download_link = f"[📥 Download]({firmware_download_url})"
            else:
                firmware_download_url = ""
                download_link = "—"
            
            # Format supported models - prefer "Applied to:" text if available
            # Make model names clickable links to the firmware download
            applied_to = firmware.get('applied_to', '')
            if applied_to and firmware_download_url:
                # Extract model names from "Applied to:" text and make them links
                # Pattern: "Applied to: DS-1200KI(B)" or "Applied to: DS-2CD2047G2-LU/SL(2.8mm)(C)"
                models_found = re.findall(HIKVISION_MODEL_PATTERN, applied_to, re.IGNORECASE)
                
                if models_found:
                    display_models = models_found[:_README_APPLIED_TO_DISPLAY_LIMIT]
                    models_text = 'Applied to: '
                    linked_parts = []
                    for model_name in display_models:
                        linked_parts.append(f"[{model_name}]({firmware_download_url})")
                    models_text += ', '.join(linked_parts)
                    remaining = len(models_found) - len(display_models)
                    if remaining > 0:
                        models_text += f', and {remaining} more'
                else:
                    # No models found, use text as-is
                    models_text = applied_to
            elif applied_to:
                # Have "Applied to:" text but no download URL yet
                models_found = re.findall(HIKVISION_MODEL_PATTERN, applied_to, re.IGNORECASE)
                if len(models_found) > _README_APPLIED_TO_DISPLAY_LIMIT:
                    shown = ', '.join(models_found[:_README_APPLIED_TO_DISPLAY_LIMIT])
                    models_text = (
                        f'Applied to: {shown}, and '
                        f'{len(models_found) - _README_APPLIED_TO_DISPLAY_LIMIT} more'
                    )
                else:
                    models_text = applied_to
            elif supported_models and len(supported_models) > 0:
                # Show up to 3 models, then "and X more" if there are more
                if firmware_download_url:
                    # Make model names clickable
                    linked_models = [f"[{m}]({firmware_download_url})" for m in supported_models[:3]]
                    if len(supported_models) <= 3:
                        models_text = ', '.join(linked_models)
                    else:
                        models_text = ', '.join(linked_models) + f', and {len(supported_models) - 3} more'
                else:
                    if len(supported_models) <= 3:
                        models_text = ', '.join(supported_models)
                    else:
                        models_text = ', '.join(supported_models[:3]) + f', and {len(supported_models) - 3} more'
            else:
                # Fallback to primary model
                if firmware_download_url:
                    models_text = f"[{model}]({firmware_download_url})"
                else:
                    models_text = model
            
            # Format version
            version_link = version
            
            # Notes column: short changes summary + optional PDF link
            notes_display = format_firmware_notes_summary(firmware)
            
            # Add beta warning
            if is_beta:
                notes_display = f"⚠️ Beta firmware. {notes_display}".strip()
            if not notes_display:
                notes_display = '—'
            
            # Escape pipe characters in content
            notes_display = notes_display.replace('|', '\\|')
            models_text = models_text.replace('|', '\\|')
            
            section += f"| {version_link} | {models_text} | {date} | {download_link} | {notes_display} |\n"
            total_count += 1
        
        # Close the details tag
        section += "\n</details>\n"
        
        firmware_sections.append(section)
    
    # The full firmware table is intentionally NOT embedded in README.md anymore:
    # it was several MB and made the page slow on GitHub. It lives in the GitHub
    # Pages search UI (docs/) and firmware_index.json instead — see the "Firmware
    # list" section of readme_header.md. firmware_sections is still built above so
    # total_count stays accurate, but it is not appended.
    _ = firmware_sections  # intentionally unused
    readme_content = readme_header.replace('Total: 0', f'Total: {total_count}')
    return readme_content


def github_release_page_url(download_url: str | None) -> str | None:
    """Map /releases/download/{tag}/file.zip to the release page for that tag."""
    url = (download_url or '').strip()
    match = re.search(rf'github\.com/{re.escape(GITHUB_REPO)}/releases/download/([^/]+)/', url)
    if match:
        return f'https://github.com/{GITHUB_REPO}/releases/tag/{match.group(1)}'
    return None


def index_models_for_firmware(firmware: Dict[str, Any]) -> List[str]:
    """Return normalized model keys that should resolve to this firmware row.

    Prefer ``model`` + models parsed from ``applied_to``. The catalog
    ``supported_models`` list is often broader than a real release-note line and
    has caused wrong packages (e.g. DS-2CD1383G2 on a DS-2CD1063G2 build).

    Exception: legacy scrapes synthesized ``applied_to`` with a hard cap of 8
    models (``supported_models[:8]``). Those rows still carry the full shared
    package list in ``supported_models``; index that full list so secondary SKUs
    resolve. ``generate_firmware_index`` prefers a closer primary model when
    versions tie, so a dedicated row still wins over a bulk sibling package.
    """
    models: List[str] = []
    seen: set[str] = set()
    applied_models: List[str] = []

    def add(raw: str) -> None:
        for key in index_alias_keys(raw):
            if not key or key == 'UNKNOWN' or key in seen:
                continue
            seen.add(key)
            models.append(key)

    applied_to = firmware.get('applied_to', '') or ''
    for match in re.findall(HIKVISION_MODEL_PATTERN, applied_to, re.IGNORECASE):
        applied_models.append(normalize_product_model(match))

    add(firmware.get('model', ''))
    for match in applied_models:
        add(match)

    supported_norm = [
        normalize_product_model(str(supported))
        for supported in firmware.get('supported_models') or []
        if str(supported).strip()
    ]

    legacy_truncated = (
        len(applied_models) == 8
        and len(supported_norm) > 8
        and applied_models == supported_norm[:8]
    )
    if legacy_truncated or not applied_models:
        for supported in supported_norm:
            add(supported)

    return models


def ha_firmware_record(firmware: Dict[str, Any]) -> Dict[str, Any]:
    """Shape one archive row for Home Assistant / API consumers."""
    download_url = (firmware.get('download_url') or '').strip()
    notes = (firmware.get('notes') or '').strip()
    changes = (firmware.get('changes') or '').strip()
    release_page = github_release_page_url(download_url) or ARCHIVE_RELEASES_URL
    return {
        'model': firmware.get('model', ''),
        'hardware_version': (firmware.get('hardware_version') or 'UNKNOWN').strip(),
        'version': firmware.get('version', ''),
        'date': firmware.get('date', ''),
        'filename': firmware.get('filename', ''),
        'download_url': download_url,
        'applied_to': firmware.get('applied_to', ''),
        'changes': changes,
        'notes': notes,
        'notes_pdf_url': notes if notes.startswith('http') else '',
        'release_page_url': release_page,
        'license_url': LICENSE_URL,
        'archive_url': f'https://github.com/{GITHUB_REPO}',
    }


def _model_series_token(model: str) -> str:
    parts = (model or '').upper().split('-')
    return parts[1] if len(parts) >= 2 else (model or '').upper()


def model_match_score(device: str, candidate: str) -> int:
    """Higher score = closer match between an index key and a row's primary model."""
    device = normalize_product_model(device)
    candidate = normalize_product_model(candidate)
    if not device or not candidate:
        return 0
    if device == candidate:
        return 10_000
    if device.startswith(candidate) or candidate.startswith(device):
        return 5_000 + min(len(device), len(candidate))
    if _model_series_token(device) != _model_series_token(candidate):
        return 0
    return 1_000 + min(len(device), len(candidate))


_BUILD_CODE_RE = re.compile(r'V?\d+\.\d+\.\d+[_ ](\d{6})(?!\d)', re.I)


def firmware_build_code(record: Dict[str, Any]) -> int:
    """YYMMDD build stamp from the filename/URL (e.g. V5.8.41_260714 → 260714), or 0.

    Hikvision republishes the same x.y.z with newer builds, so this breaks
    version ties in favour of the newer build.
    """
    for field in ('filename', 'download_url'):
        match = _BUILD_CODE_RE.search(str(record.get(field) or ''))
        if match:
            return int(match.group(1))
    return 0


_REGION_TAG_RE = re.compile(r'Firmware_([A-Za-z]+)_V\d', re.I)


def firmware_is_regional(record: Dict[str, Any]) -> bool:
    """True for region-tagged packages such as Firmware_Asia_V… or Firmware_Europe_V….

    At the same version these rank below the generic package, so a newer
    regional build of a sibling model doesn't replace a model's own firmware.
    """
    match = _REGION_TAG_RE.search(str(record.get('filename') or ''))
    return bool(match) and match.group(1).lower() != 'en'


def generate_firmware_index() -> Dict[str, Any]:
    """Build model → best firmware metadata index for integrations (e.g. Home Assistant)."""
    firmwares_live = load_json('firmwares_live.json')
    firmwares_manual = load_json('firmwares_manual.json')
    all_firmwares = {**firmwares_live, **firmwares_manual}

    # model -> list of HA records (one per archive row that references the model)
    by_model: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for firmware in all_firmwares.values():
        if not isinstance(firmware, dict):
            continue
        if not firmware.get('version') or not firmware.get('download_url'):
            continue
        record = ha_firmware_record(firmware)
        for model_key in index_models_for_firmware(firmware):
            by_model[model_key].append(record)

    models_index: Dict[str, Any] = {}
    for model_key, records in by_model.items():
        records.sort(
            key=lambda r: (
                parse_version(r.get('version', '0')),
                not firmware_is_regional(r),
                firmware_build_code(r),
                model_match_score(model_key, r.get('model', '')),
            ),
            reverse=True,
        )
        by_hw: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for record in records:
            hw = (record.get('hardware_version') or 'UNKNOWN').upper()
            by_hw[hw].append(record)
        hw_latest = {
            hw: sorted(
                rows,
                key=lambda r: (
                    parse_version(r.get('version', '0')),
                    not firmware_is_regional(r),
                    firmware_build_code(r),
                    model_match_score(model_key, r.get('model', '')),
                ),
                reverse=True,
            )[0]
            for hw, rows in by_hw.items()
        }
        models_index[model_key] = {
            'latest': records[0],
            'by_hardware_version': hw_latest,
            'all_versions': records,
        }

    return {
        'schema_version': 1,
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'archive_releases_url': ARCHIVE_RELEASES_URL,
        'license_url': LICENSE_URL,
        'models': models_index,
    }


def format_firmware_notes_summary(firmware: Dict) -> str:
    """Short changes text plus optional release-note PDF link (matches README Notes column)."""
    changes = (firmware.get('changes') or '').strip()
    notes = (firmware.get('notes') or '').strip()
    parts: List[str] = []
    if changes:
        parts.append(changes)
    if notes.startswith('http'):
        parts.append(f'[📄 Release Notes]({notes})')
    return ' · '.join(parts)


def generate_release_body(firmware_files: List[str]) -> str:
    """Generate release body with device info and download links.
    
    Args:
        firmware_files: List of firmware filenames in this release
        
    Returns:
        Markdown formatted release body
    """
    firmwares_live = load_json('firmwares_live.json')
    firmwares_manual = load_json('firmwares_manual.json')
    all_firmwares = {**firmwares_live, **firmwares_manual}
    
    # Find firmwares that match the uploaded files
    release_firmwares = []
    for filename in firmware_files:
        for key, fw in all_firmwares.items():
            if fw.get('filename') == filename:
                release_firmwares.append(fw)
                break
    
    if not release_firmwares:
        return "Automated firmware archive update.\n\nNew firmwares may have been added. Check the README for details."
    
    # Build release body
    body = "## Firmware Updates\n\n"
    body += "This release includes the following firmware files:\n\n"
    
    github_repo = "JoeyGE0/hikvision-fw-archive"
    license_url = "https://www.hikvision.com/en/policies/materials-license-agreement/"
    
    for fw in release_firmwares:
        model = fw.get('model', 'Unknown')
        version = fw.get('version', '')
        date = fw.get('date', '')
        filename = fw.get('filename', '')
        applied_to = fw.get('applied_to', '')
        supported_models = fw.get('supported_models', [])
        
        # Format device info
        if applied_to:
            device_info = applied_to
        elif supported_models:
            device_info = ', '.join(supported_models[:5])
            if len(supported_models) > 5:
                device_info += f', and {len(supported_models) - 5} more'
        else:
            device_info = model
        
        # Prefer stable tag URL from JSON (latest/download 404s when file is on an older release)
        stored_url = (fw.get('download_url') or '').strip()
        # ...but only when it actually points at this file.
        if (
            stored_url
            and '/releases/download/' in stored_url
            and '/latest/download/' not in stored_url
            and (not filename or stored_url.split('?')[0].endswith('/' + filename))
        ):
            download_url = stored_url
        elif filename:
            download_url = f"https://github.com/{github_repo}/releases/latest/download/{filename}"
        else:
            download_url = ''
        if download_url:
            download_link = f"[📥 Download {filename or 'firmware'}]({download_url})"
        else:
            download_link = "Link not available"
        
        notes_summary = format_firmware_notes_summary(fw)

        body += f"### {model} - v{version}\n\n"
        body += f"- **Supported Devices:** {device_info}\n"
        if date:
            body += f"- **Release Date:** {date}\n"
        body += f"- **Download:** {download_link}\n"
        if notes_summary:
            body += f"- **Changes:** {notes_summary}\n"
        body += "\n"
    
    body += f"---\n\n"
    body += f"⚠️ **Important:** By downloading and using these firmware files, you agree to be bound by the [Hikvision Materials License Agreement]({license_url}).\n\n"
    body += "Please read the agreement before downloading or using any firmware files."
    
    return body


def _search_build_record(rec: Dict[str, Any]) -> Dict[str, str]:
    """One compact firmware row for the Pages search UI."""
    changes = (rec.get('changes') or '').strip()
    if len(changes) > 280:
        changes = changes[:277].rstrip() + '…'
    notes_pdf = (rec.get('notes_pdf_url') or '').strip()
    if not notes_pdf:
        notes = (rec.get('notes') or '').strip()
        if notes.startswith('http'):
            notes_pdf = notes
    out = {
        'v': (rec.get('version') or '').strip(),
        'd': (rec.get('date') or '').strip(),
        'f': (rec.get('filename') or '').strip(),
        'u': (rec.get('download_url') or '').strip(),
    }
    if changes:
        out['c'] = changes
    if notes_pdf:
        out['n'] = notes_pdf
    release_page = (rec.get('release_page_url') or '').strip()
    if release_page:
        out['r'] = release_page
    return out


def generate_search_data(index: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Compact model → firmware map for the GitHub Pages search UI."""
    if index is None:
        index = generate_firmware_index()
    models_out: Dict[str, Any] = {}
    for model_key, entry in (index.get('models') or {}).items():
        if not isinstance(entry, dict):
            continue
        by_hw = entry.get('by_hardware_version') or {}
        all_versions = entry.get('all_versions') or []
        hw_map: Dict[str, List[Dict[str, str]]] = {}

        if isinstance(by_hw, dict) and by_hw:
            for hw, latest in by_hw.items():
                builds = [
                    rec
                    for rec in all_versions
                    if (rec.get('hardware_version') or 'UNKNOWN').upper() == str(hw).upper()
                ]
                if not builds and isinstance(latest, dict):
                    builds = [latest]
                # Deduplicate by version+filename while keeping newest-first order
                seen: set[tuple] = set()
                compact: List[Dict[str, str]] = []
                for rec in builds:
                    key = (
                        (rec.get('version') or '').strip(),
                        (rec.get('filename') or '').strip(),
                        (rec.get('download_url') or '').strip(),
                    )
                    if not key[0] or key in seen:
                        continue
                    seen.add(key)
                    compact.append(_search_build_record(rec))
                if compact:
                    hw_map[str(hw).upper()] = compact
        elif all_versions:
            hw = (all_versions[0].get('hardware_version') or 'UNKNOWN').upper()
            compact = []
            seen = set()
            for rec in all_versions:
                key = (
                    (rec.get('version') or '').strip(),
                    (rec.get('filename') or '').strip(),
                    (rec.get('download_url') or '').strip(),
                )
                if not key[0] or key in seen:
                    continue
                seen.add(key)
                compact.append(_search_build_record(rec))
            if compact:
                hw_map[hw] = compact

        if hw_map:
            models_out[model_key] = {'hw': hw_map}

    return {
        'generated_at': index.get('generated_at')
        or datetime.now(timezone.utc).isoformat(),
        'models': models_out,
    }


def _slim_index_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Drop empty and derived fields. Callers still have version, URL, applied_to, notes."""
    if not isinstance(record, dict):
        return {}
    slim: Dict[str, Any] = {}
    for key, value in record.items():
        if key in _DERIVED_INDEX_FIELDS or value is None or value == '':
            continue
        slim[key] = value
    return slim


def _firmware_row_id(record: Dict[str, Any]) -> tuple:
    return (
        str(record.get('version') or ''),
        str(record.get('filename') or ''),
        str(record.get('download_url') or ''),
        str(record.get('hardware_version') or ''),
    )


def publishable_firmware_index(
    index: Dict[str, Any],
    *,
    include_all_versions: bool = True,
) -> Dict[str, Any]:
    """Index JSON that stays under GitHub's file cap.

    ``latest`` and ``by_hardware_version`` stay inline dicts so the current
    Home Assistant integration can read them. Identical single-hardware copies
    of ``latest`` are omitted. ``all_versions`` stays for newer matching, and
    is dropped only when the file would otherwise get too close to 100 MiB.
    """
    models_out: Dict[str, Any] = {}
    for model_key, entry in (index.get('models') or {}).items():
        if not isinstance(entry, dict):
            continue
        latest = _slim_index_record(entry.get('latest') or {})
        published: Dict[str, Any] = {'latest': latest}
        by_hw_in = entry.get('by_hardware_version') or {}
        by_hw: Dict[str, Any] = {}
        if isinstance(by_hw_in, dict):
            for hw, rec in by_hw_in.items():
                slim = _slim_index_record(rec if isinstance(rec, dict) else {})
                if len(by_hw_in) == 1 and _firmware_row_id(slim) == _firmware_row_id(latest):
                    continue
                by_hw[str(hw)] = slim
        if by_hw:
            published['by_hardware_version'] = by_hw
        if include_all_versions:
            seen: set[tuple] = set()
            versions: List[Dict[str, Any]] = []
            for rec in entry.get('all_versions') or []:
                slim = _slim_index_record(rec if isinstance(rec, dict) else {})
                row_id = _firmware_row_id(slim)
                if not row_id[0] or row_id in seen:
                    continue
                seen.add(row_id)
                versions.append(slim)
            if versions:
                published['all_versions'] = versions
        models_out[model_key] = published
    return {
        'schema_version': 1,
        'generated_at': index.get('generated_at') or datetime.now(timezone.utc).isoformat(),
        'archive_releases_url': index.get('archive_releases_url') or ARCHIVE_RELEASES_URL,
        'license_url': index.get('license_url') or LICENSE_URL,
        'models': models_out,
    }


def dumps_firmware_index(
    index: Dict[str, Any],
    *,
    budget_bytes: int = INDEX_PUBLISH_BUDGET_BYTES,
) -> bytes:
    """Compact UTF-8 JSON, dropping history rows if needed to stay pushable."""
    published = publishable_firmware_index(index, include_all_versions=True)
    raw = json.dumps(published, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(raw) >= budget_bytes:
        published = publishable_firmware_index(index, include_all_versions=False)
        raw = json.dumps(published, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        logger.warning(
            'firmware_index.json omitted all_versions to stay under GitHub 100 MiB (%.1f MiB)',
            len(raw) / (1024 * 1024),
        )
    if len(raw) >= GITHUB_MAX_BLOB_BYTES:
        raise RuntimeError(
            f'firmware_index.json is {len(raw)} bytes, over GitHub\'s 100 MiB limit'
        )
    return raw


def _keep_generated_at_if_unchanged(index: Dict[str, Any], path: Path) -> Dict[str, Any]:
    """Reuse the old timestamp when nothing else changed.

    Otherwise every run (even a failed scrape) rewrites the ~70 MiB index and
    search data just to bump generated_at, adding a big blob to git history.
    """
    try:
        old_bytes = path.read_bytes()
        old_ts = json.loads(old_bytes).get('generated_at')
    except (OSError, ValueError, AttributeError):
        return index
    if not old_ts:
        return index
    candidate = {**index, 'generated_at': old_ts}
    try:
        if dumps_firmware_index(candidate) == old_bytes:
            logger.info('firmware_index.json unchanged; keeping generated_at %s', old_ts)
            return candidate
    except RuntimeError:
        pass
    return index


def main():
    """Generate README and integration index files."""
    logger.info("Generating README...")
    readme_content = generate_readme()

    output_file = Path('README.md')
    output_file.write_text(readme_content, encoding='utf-8')
    logger.info(f"README generated: {output_file}")

    logger.info("Generating firmware_index.json for integrations...")
    index = generate_firmware_index()
    index = _keep_generated_at_if_unchanged(index, Path('firmware_index.json'))
    index_bytes = dumps_firmware_index(index)
    Path('firmware_index.json').write_bytes(index_bytes)
    logger.info(
        "firmware_index.json generated (%s models, %.1f MiB)",
        len(index.get('models', {})),
        len(index_bytes) / (1024 * 1024),
    )

    logger.info("Generating docs/search-data.json for firmware search UI...")
    search_data = generate_search_data(index)
    docs_dir = Path('docs')
    docs_dir.mkdir(exist_ok=True)
    search_path = docs_dir / 'search-data.json'
    search_path.write_text(
        json.dumps(search_data, ensure_ascii=False, separators=(',', ':')),
        encoding='utf-8',
    )
    logger.info(
        "search-data.json generated (%s models, %.1f MB)",
        len(search_data.get('models', {})),
        search_path.stat().st_size / (1024 * 1024),
    )

    # Count total firmwares
    firmwares_live = load_json('firmwares_live.json')
    firmwares_manual = load_json('firmwares_manual.json')
    total = len(firmwares_live) + len(firmwares_manual)
    logger.info(f"Total firmwares: {total}")


if __name__ == '__main__':
    main()