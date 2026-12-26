"""Shared smartctl snapshots and reporting for the disk-smart checks."""

import argparse
import json
import re
from time import monotonic
from typing import NamedTuple, Optional

from . import args, base, cache, lftest, shell, time, txt
from .globals import STATE_CRIT, STATE_OK, STATE_UNKNOWN, STATE_WARN

__version__ = '2026122601'

_TTL = 8 * 3600
_LIMIT = 4 * 1024 * 1024
_SCAN = ['smartctl', '--scan-open']
_DEVICE = re.compile(r'(/dev/(?:bus/)?[a-zA-Z0-9_-]+)(?:\s+-d\s+([a-zA-Z0-9_,+.-]+))?')


class Reading(NamedTuple):
    """One drive finding, with an optional numeric measurement."""

    name: str
    value: Optional[int]
    state: int = STATE_OK
    unit: str = ''


# Attribute IDs are vendor-specific. Never treat an unknown raw value (for
# example a packed error rate) as an error count. Firmware thresholds apply
# even to attributes absent from the catalogue.
_COMMON = {
    5: ('realloc|retired', 'reallocated sectors'),
    10: ('spin_retry', 'spin retries'),
    11: ('calibration_retry', 'calibration retries'),
    13: ('read_soft|soft_read', 'soft read errors'),
    183: ('runtime_bad_block', 'bad blocks'),
    184: ('end.to.end', 'end-to-end errors'),
    187: ('reported_uncorrect|uncorrectable', 'reported uncorrectable errors'),
    188: ('command_timeout', 'command timeouts'),
    196: ('realloc', 'reallocation events'),
    197: ('current_pending|total_pending', 'pending sectors'),
    198: ('offline_uncorrect|total_offl_uncorrect', 'offline uncorrectable sectors'),
    199: ('crc_error', 'interface CRC errors'),
}
_ATTRIBUTE_WARNINGS = {
    'unknown': _COMMON,
    'hdd': {
        **_COMMON,
        189: ('high_fly_writes', 'high fly writes'),
        191: ('g-sense', 'shock events'),
        200: ('write_error|multi_zone_error', 'write errors'),
        201: ('soft_read', 'soft read errors'),
        206: ('flying_height', 'flying height errors'),
        223: ('load_retry', 'load retries'),
    },
    'ssd': {
        **_COMMON,
        5: ('realloc|retired', 'retired blocks'),
        170: ('grown_failing_block', 'failing blocks'),
        171: ('program_fail', 'program failures'),
        172: ('erase_fail', 'erase failures'),
        175: ('program_fail', 'chip program failures'),
        176: ('erase_fail', 'chip erase failures'),
        181: ('program_fail', 'program failures'),
        182: ('erase_fail', 'erase failures'),
    },
}
# These names report remaining endurance in VALUE, not RAW_VALUE. A vendor
# may use the same ID for an unrelated counter (e.g. 233 SandForce_Internal).
_LIFE_REMAINING = {
    169: {'Remaining_Lifetime_Perc'},
    202: {'Percent_Lifetime_Remain'},
    209: {'Remaining_Lifetime_Perc'},
    231: {'SSD_Life_Left'},
    233: {'Media_Wearout_Indicator', 'Remaining_Lifetime_Perc'},
}
_NVME = {
    'available spare': 'available_spare',
    'available spare threshold': 'available_spare_threshold',
    'critical comp. temperature time': 'critical_comp_time',
    'critical warning': 'critical_warning',
    'error information log entries': 'num_err_log_entries',
    'media and data integrity errors': 'media_errors',
    'percentage used': 'percentage_used',
    'power cycles': 'power_cycles',
    'power on hours': 'power_on_hours',
    'temperature': 'temperature',
    'unsafe shutdowns': 'unsafe_shutdowns',
    'warning comp. temperature time': 'warning_temp_time',
}
_STATISTICS = {
    'Current Temperature': 'temperature',
    'Lifetime Power-On Resets': 'power_cycles',
    'Number of Interface CRC Errors': 'interface_crc_errors',
    'Number of Mechanical Start Failures': 'mechanical_start_failures',
    'Number of Reallocated Logical Sectors': 'reallocated_sectors',
    'Number of Reported Uncorrectable Errors': 'uncorrectable_errors',
    'Pending Error Count': 'pending_errors',
    'Percentage Used Endurance Indicator': 'percentage_used',
    'Power-on Hours': 'power_on_hours',
    'Time in Over-Temperature': 'over_temperature',
    'Time in Under-Temperature': 'under_temperature',
}


def _attribute(data, number, name, raw, failure, value, worst, threshold):
    if not isinstance(name, str) or type(number) is not int or type(raw) is not int:
        raise ValueError('Invalid ATA attribute')
    if not 1 <= number <= 254 or any(
        field is not None and (type(field) is not int or not 0 <= field <= 255)
        for field in (value, worst, threshold)
    ):
        raise ValueError('Invalid normalized ATA attribute')
    if number == 9:
        data.setdefault('power_on_hours', raw)
    if number == 12:
        data.setdefault('power_cycles', raw)
    if number in (190, 194, 231) and 'temp' in name.lower():
        temperature = raw // 10 if name.endswith('_x10') else raw & 255
        data.setdefault('temperature', temperature)
    rule = _ATTRIBUTE_WARNINGS[data.get('medium', 'unknown')].get(number)
    label = f'{number} {name}'
    state = STATE_OK
    if rule and re.search(rule[0], name, re.I):
        label += f' ({rule[1]})'
        if raw > 0:
            state = STATE_WARN
    if data.get('medium') != 'hdd':
        if number == 202 and name in ('Percent_Lifetime_Used', 'Perc_Rated_Life_Used'):
            data['percentage_used'] = raw
        elif (
            name in _LIFE_REMAINING.get(number, ())
            and value is not None
            and value <= 100
        ):
            data.setdefault('percentage_used', 100 - value)
    # smartctl may omit WHEN_FAILED. Apply the drive's own limits to all
    # vendor IDs, including those whose raw encoding is undocumented.
    if failure and failure != '-':
        state = STATE_CRIT if failure.lower() in ('now', 'failing_now') else STATE_WARN
    elif threshold and threshold != 255:
        if value is not None and value <= threshold:
            state = STATE_CRIT
            label += f' (value {value} <= threshold {threshold})'
        elif worst is not None and worst <= threshold:
            state = STATE_WARN
            label += f' (worst {worst} <= threshold {threshold})'
    data.setdefault('attributes', []).append((label, raw, state))


def _json_data(doc):
    data = {}
    if doc.get('rotation_rate') is not None:
        data['medium'] = 'hdd' if doc['rotation_rate'] else 'ssd'
    data['family'] = doc.get('model_family')
    data['model'] = (
        doc.get('model_name') or doc.get('scsi_model_name') or doc.get('scsi_product')
    )
    data['serial'] = doc.get('serial_number')
    data['passed'] = doc.get('smart_status', {}).get('passed')
    data['temperature'] = doc.get('temperature', {}).get('current')
    data['power_on_hours'] = doc.get('power_on_time', {}).get('hours')
    data['power_cycles'] = doc.get('power_cycle_count')
    data = {k: v for k, v in data.items() if v is not None}
    nvme = doc.get('nvme_smart_health_information_log', {})
    for key in _NVME.values():
        if key in nvme:
            data[key] = nvme[key]
    for index, value in enumerate(nvme.get('temperature_sensors', []), 1):
        if value is not None:
            data[f'sensor_{index}'] = value
    for row in doc.get('ata_smart_attributes', {}).get('table', []):
        _attribute(
            data,
            row['id'],
            row['name'],
            row['raw']['value'],
            row.get('when_failed'),
            row.get('value'),
            row.get('worst'),
            row.get('thresh'),
        )
    for page in doc.get('ata_device_statistics', {}).get('pages', []):
        for row in page.get('table', []):
            metric = _STATISTICS.get(row.get('name'))
            if metric and 'value' in row and not row.get('flags', {}).get('normalized'):
                data.setdefault(metric, row['value'])
    errors = doc.get('ata_smart_error_log', {})
    for kind in ('extended', 'summary'):
        if 'count' in errors.get(kind, {}):
            data['errors'] = errors[kind]['count']
            break
    for operation, counters in doc.get('scsi_error_counter_log', {}).items():
        if 'total_uncorrected_errors' in counters:
            data[f'{operation}_errors'] = counters['total_uncorrected_errors']
    tests = doc.get('ata_smart_self_test_log', {})
    for log in (
        tests.get('extended', {}),
        tests.get('standard', {}),
        doc.get('nvme_self_test_log', {}),
    ):
        if 'table' in log or log.get('count') == 0:
            data['tests'] = []
            for row in log.get('table', []):
                result = row.get('status') or row.get('self_test_result')
                data['tests'].append((result['string'], result.get('passed')))
            break
    for key, row in doc.items():
        if key.startswith('scsi_self_test_'):
            data.setdefault('tests', []).append((row['result']['string'], None))
    return data


_IDENTITY = {
    'device model': 'model',
    'model family': 'family',
    'model number': 'model',
    'product': 'model',
    'serial number': 'serial',
}
_ATTR = re.compile(
    r'^\s*(\d+)\s+(\S+)\s+(?:[A-Z+-]{6}|0x[\da-fA-F]+)\s+'
    r'(\d+|---)\s+(\d+|---)\s+(\d+|---)\s+(?:(?:Pre-fail|Old_age)\s+\S+\s+)?'
    r'(\S+)\s+(-?\d+)'
)


def _text_row(data, line):
    """Read one tabular ATA, SCSI or NVMe line."""
    match = _ATTR.match(line)
    if match:
        number, name, value, worst, threshold, failure, raw = match.groups()
        _attribute(
            data,
            int(number),
            name,
            int(raw),
            failure,
            *(
                None if field == '---' else int(field)
                for field in (value, worst, threshold)
            ),
        )
        return
    match = re.match(r'^0x\w+\s+0x\w+\s+\d+\s+(-?\d+)\s+(\S+)\s+(.+)', line)
    if match:
        metric = _STATISTICS.get(match[3].strip())
        if metric and 'N' not in match[2]:
            data.setdefault(metric, int(match[1]))
        return
    match = re.search(r'Accumulated power on time, hours:minutes\s+(\d+):', line)
    if match:
        data['power_on_hours'] = int(match[1])
        return
    match = re.match(r'Error (\d+) .*occurred at disk', line)
    if match:
        data.setdefault('errors', int(match[1]))
        return
    if re.match(r'^(?:#\s*\d+\s+|\s*\d+\s+(?:Short|Extended|Vendor))', line, re.I):
        status = re.search(
            r'(Completed|Aborted|Interrupted|Self-test routine in progress|Failed).*?(?=\s{2,}|$)',
            line,
            re.I,
        )
        if status:
            data.setdefault('tests', []).append((status[0], None))


def _text_data(output):
    data = {}
    for line in output.splitlines():
        key, _, value = line.partition(':')
        key = ' '.join(key.lower().split())
        value = value.strip()
        if key in _IDENTITY:
            data[_IDENTITY[key]] = value
        elif key == 'rotation rate':
            data['medium'] = 'ssd' if 'Solid State' in value else 'hdd'
        elif key in (
            'smart overall-health self-assessment test result',
            'smart health status',
        ):
            data['passed'] = value.upper() in ('OK', 'PASSED')
        elif key in ('current drive temperature', 'current temperature') and re.match(
            r'-?\d', value
        ):
            data['temperature'] = int(value.split()[0])
        elif key in _NVME or re.fullmatch(r'temperature sensor \d+', key):
            metric = _NVME.get(key, 'sensor_' + key.split()[-1])
            number = re.sub("[,\u2019']", '', value.split()[0].rstrip('%'))
            data[metric] = int(number, 16 if number.startswith('0x') else 10)
        elif key in ('ata error count', 'device error count', 'error count'):
            data['errors'] = int(value.split()[0])
        elif line.startswith('No Errors Logged'):
            data.setdefault('errors', 0)
        elif re.match(r'^\s*(read|write|verify):\s+\d', line):
            data[f'{key}_errors'] = int(value.split()[-1])
        elif line.lower().startswith('no self-tests'):
            data['tests'] = []
        else:
            _text_row(data, line)
    return data


def _diagnostic(stdout, stderr):
    return ' '.join((stderr + ' ' + stdout).split())[:1024] or 'no output'


def parse(stdout, stderr='', status=0):
    """Decode one smartctl response, preserving independent SMART status bits.

    Parameters
    ----------
    stdout, stderr : str
        Command output in JSON or text form and diagnostics.
    status : int
        smartctl exit bit mask.

    Returns
    -------
    tuple
        Success and normalized readings, or failure and bounded diagnostics.
    """
    if (
        not isinstance(stdout, str)
        or not isinstance(stderr, str)
        or type(status) is not int
    ):
        return False, 'Invalid smartctl response'
    try:
        if stdout.lstrip().startswith('{'):
            doc = json.loads(stdout)
            smartctl = doc.get('smartctl', {})
            status |= smartctl.get('exit_status', 0)
            diagnostics = [item['string'] for item in smartctl.get('messages', [])]
            stderr = ' '.join([stderr, *diagnostics])
            data = _json_data(doc)
        else:
            data = _text_data(stdout)
        if not 0 <= status <= 255 or status & 3:
            raise ValueError(f'smartctl exit {status}')
        if not data.keys() - {'family', 'medium', 'model', 'serial'}:
            raise ValueError('No SMART readings')
        for key, value in data.items():
            if key in ('attributes', 'tests'):
                continue
            expected = int
            if key in ('family', 'medium', 'model', 'serial'):
                expected = str
            elif key == 'passed':
                expected = bool
            if type(value) is not expected:
                raise ValueError(f'Invalid {key}')
            if (
                expected is int
                and value < 0
                and key != 'temperature'
                and not key.startswith('sensor_')
            ):
                raise ValueError(f'Negative {key}')
        for message, passed in data.get('tests', []):
            if not isinstance(message, str) or (
                passed is not None and type(passed) is not bool
            ):
                raise ValueError('Invalid self-test')
    except (
        AttributeError,
        IndexError,
        KeyError,
        RecursionError,
        TypeError,
        ValueError,
    ) as exc:
        return False, f'{str(exc)[:160]}: {_diagnostic(stdout, stderr)}'
    data['status'] = status
    if status & 4:
        data['partial'] = _diagnostic(stdout, stderr)
    return True, data


def _execute(command, deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        return False, 'Timeout collecting SMART data'
    return shell.shell_exec(command, timeout=remaining, max_bytes=_LIMIT)


def _read(device, deadline):
    key = 'disk-smart:v1:' + device
    cached = cache.get(key)
    if cached:
        try:
            snapshot = json.loads(cached)
            if isinstance(snapshot, list) and len(snapshot) == 3:
                success, data = parse(*snapshot)
                if success and 'partial' not in data:
                    return True, data
        except (TypeError, ValueError, RecursionError):
            pass
    path, _, kind = device.partition(' -d ')
    target = [f'--device={kind}', path] if kind else [path]
    success, output = _execute(['smartctl', '--xall', '--json', *target], deadline)
    if not success:
        return False, output
    stdout, stderr, status = output
    if status & 1 and re.search(
        r"""(unknown|unrecognized|invalid|unsupported).*(json|['"]j['"])""",
        stderr + stdout,
        re.I,
    ):
        success, output = _execute(['smartctl', '--xall', *target], deadline)
        if not success:
            return False, output
    success, data = parse(*output)
    if success and 'partial' not in data:
        if not cache.set(key, json.dumps(output), expire=time.now() + _TTL):
            data['partial'] = 'Cannot save the SMART cache'
    return success, data


def collect(timeout):
    """Scan once and read each device, sharing successful snapshots for eight hours.

    Parameters
    ----------
    timeout : int
        Total subprocess budget in seconds.

    Returns
    -------
    tuple
        Success and a mapping of device to (success, data or error), or a scan error.
    """
    if type(timeout) is not int or not 1 <= timeout <= 3600:
        return False, 'Invalid timeout (expected 1 to 3600 seconds)'
    key = 'disk-smart:v1:scan'
    scan = cache.get(key)
    deadline = monotonic() + timeout
    fresh = not scan
    if fresh:
        success, output = _execute(_SCAN, deadline)
        if not success:
            return False, output
        scan, stderr, status = output
        if status or not scan.strip():
            return False, f'smartctl --scan-open: {_diagnostic(scan, stderr)}'
    results = {}
    for line in scan.splitlines():
        if not line.strip():
            continue
        spec = line.partition('#')[0].strip()
        match = _DEVICE.fullmatch(spec)
        if not match or not shell.safe_cli_value(match[1])[0]:
            results[line.strip()[:256]] = False, 'Cannot scan device: ' + line[:512]
            continue
        device = ' -d '.join(filter(None, match.groups()))
        results[device] = _read(device, deadline)
    if fresh and results and all(item[0] for item in results.values()):
        if not cache.set(key, scan, expire=time.now() + _TTL):
            results['scan'] = False, 'Cannot save the SMART device list'
    if not results:
        return False, 'smartctl --scan-open returned no devices'
    return True, results


def parser(description, filename, version):
    """Build the common SMART argument parser.

    Parameters
    ----------
    description, filename, version : str
        Plugin description, source path and version for the help and version output.

    Returns
    -------
    argparse.ArgumentParser
        Parser ready for check-specific options.
    """
    cli = argparse.ArgumentParser(
        description=description,
        epilog=args.epilog(filename),
        formatter_class=args.HelpFormatter,
    )
    cli.add_argument(
        '-V', '--version', action='version', version=f'%(prog)s: v{version}'
    )
    cli.add_argument('--always-ok', action='store_true', help=args.help('--always-ok'))
    cli.add_argument('--brief', action='store_true', help=args.help('--brief'))
    cli.add_argument('--ignore', action='append', help=args.help('--ignore-regex'))
    cli.add_argument('--match', action='append', help=args.help('--match'))
    cli.add_argument(
        '--no-perfdata', action='store_true', help=args.help('--no-perfdata')
    )
    cli.add_argument('--test', type=args.csv, help=args.help('--test'))
    cli.add_argument(
        '--timeout',
        type=int,
        default=8,
        help='Total smartctl timeout in seconds (1-3600). Default: %(default)s',
    )
    return cli


def run(parse_args, evaluate):
    """Run a SMART check and exit with its worst result.

    Parameters
    ----------
    parse_args : callable
        Return a namespace with the common and check-specific options.
    evaluate : callable
        Yield Reading instances given a normalized drive and the parsed options.
    """
    try:
        options = parse_args()
    except SystemExit:
        raise SystemExit(STATE_UNKNOWN) from None
    if not 1 <= options.timeout <= 3600:
        base.oao('Use --timeout between 1 and 3600 seconds.', STATE_UNKNOWN)
    match = [
        base.coe(item) for item in txt.compile_regex(options.match or [], '--match')
    ]
    ignore = [
        base.coe(item) for item in txt.compile_regex(options.ignore or [], '--ignore')
    ]
    if options.test is not None:
        try:
            drives = {'/dev/sda': parse(*lftest.test(options.test))}
        except ValueError:
            base.oao('Invalid test data.', STATE_UNKNOWN)
    else:
        success, drives = collect(options.timeout)
        if not success:
            base.oao(f'smartctl: {drives}', STATE_WARN, always_ok=options.always_ok)
    lines = []
    metrics = ''
    state = STATE_OK
    checked = 0
    for device, (success, data) in drives.items():
        names = [device, device.split()[0], device.split()[0].removeprefix('/dev/')]
        identity = []
        if success:
            identity = [
                data[key] for key in ('family', 'model', 'serial') if data.get(key)
            ]
        if not txt.is_wanted(tuple(names + identity), match, ignore):
            continue
        checked += 1
        if not success:
            lines.append(f'{device}: {data} {base.state2str(STATE_WARN)}')
            state = base.get_worst(state, STATE_WARN)
            continue
        readings = list(evaluate(data, options))
        if not readings:
            readings.append(Reading('No applicable SMART readings', None, STATE_WARN))
        if 'partial' in data:
            readings.append(
                Reading(
                    'Incomplete smartctl result: ' + data['partial'], None, STATE_WARN
                )
            )
        prefix = re.sub(r'\W+', '_', device.removeprefix('/dev/'))
        details = []
        for name, value, severity, unit in readings:
            state = base.get_worst(state, severity)
            if value is not None:
                label = re.sub(r'\W+', '_', name.lower()).strip('_')
                metrics += base.get_perfdata(
                    f'{prefix}_{label}',
                    value,
                    '%' if unit == '%' else None,
                    warn=options.warning if unit == 'C' else None,
                    crit=options.critical if unit == 'C' else None,
                )
            if not options.brief or severity != STATE_OK:
                detail = name if value is None else f'{name}: {value}{unit}'
                details.append(detail + base.state2str(severity, prefix=' '))
        if details:
            suffix = f' ({", ".join(identity)})' if identity else ''
            lines.append(f'{device}{suffix}: {", ".join(details)}')
    header = '1 drive checked.' if checked == 1 else f'{checked} drives checked.'
    if not checked:
        header = 'Nothing checked.'
    if state != STATE_OK:
        header += base.state2str(state, prefix=' ')
    base.oao(
        '\n'.join([header, *lines]),
        state,
        metrics,
        always_ok=options.always_ok,
        no_perfdata=options.no_perfdata,
    )
