#! /usr/bin/env python3
# -*- coding: utf-8; py-indent-offset: 4 -*-
#
# Author:  Linuxfabrik GmbH, Zurich, Switzerland
# Contact: info (at) linuxfabrik (dot) ch
#          https://www.linuxfabrik.ch/
# License: The Unlicense, see LICENSE file.

# https://github.com/Linuxfabrik/lib/blob/main/CONTRIBUTING.md

"""A collection of text functions.

The functions "to_text()" and "to_bytes()" were originally copied from
Ansible (BSD license), then simplified for Python 3 only. Upstream now
lives at ansible/module_utils/common/text/converters.py (historically
module_utils/_text.py); see the comment above to_bytes() for what we
intentionally left out and where to re-check it.
"""

__author__ = 'Linuxfabrik GmbH, Zurich/Switzerland'
__version__ = '2026122201'

import html
import operator
import re

_SURROGATE_ERRORS = frozenset(
    (
        None,
        'surrogate_or_replace',
        'surrogate_or_strict',
        'surrogate_then_replace',
    )
)

ANSI_ESCAPE_PATTERN = re.compile(
    r'\x1b(?:'
    r'\[[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]'
    r'|[\x5d\x50\x58\x5e\x5f].*?(?:\x1b\\|\x07)'
    r'|[\x20-\x2f]*[\x30-\x7e]'
    r')',
    re.DOTALL,
)
# Matches an ANSI escape sequence in any of the shapes a terminal understands. The
# branches are ordered from the most specific to the catch-all, because the shorter form
# would otherwise swallow the introducer of a longer one:
#   \[[0-?]*[ -/]*[@-~]        CSI: ESC [ parameters intermediates final byte. Covers SGR
#                              colors (ESC[0;32m), cursor moves (ESC[0D) and line erasure
#                              (ESC[2K) alike.
#   []PX^_].*?(ESC \ | BEL)    OSC, DCS, SOS, PM and APC, which carry a string (a window
#                              title, a hyperlink) up to their terminator.
#   [ -/]*[0-~]                every remaining escape: the two-character forms such as
#                              ESC c (reset) and the nF sequences with intermediate bytes.
# re.DOTALL lets the string-carrying forms span lines, which is what they are allowed to
# do. Matching the families rather than a list of known sequences is deliberate: the same
# logical color is spelled differently by different emitters (ESC[32m vs ESC[0;32m), and
# a progress indicator mixes in sequences that are not colors at all.

# The names a credential travels under. A name counts wherever it is not glued to a
# letter or digit, so `db_password`, `MYSQL_PASSWORD` and `client_secret` match while
# `bypass` and `monkey` do not. `\b` cannot do that: it treats `_` as part of a word.
# The environment variables of common clients that glue a prefix to the word without a
# separator are listed on their own; a bare `pwd` is not, since `PWD` is the working
# directory in every environment dump. `pw`, `auth`, `sig`, `sid` and the like are the
# query parameters a service uses for a secret that a URL carries without being asked.
SENSITIVE_NAMES = (
    r'password|passwd|pass|token|key|secret|api[_-]?key|access[_-]?token|http[_-]?auth'
    r'|mysql_pwd|pgpassword|sshpass'
    r'|pw|auth|sig|signature|sid|session[_-]?id|credentials?'
    r'|authorization|cookie'
)

SENSITIVE_FIELDS_PATTERN = re.compile(
    rf'(?i)((?<![a-z0-9])(?:{SENSITIVE_NAMES})\s*=\s*|sshpass\s+-p\s*)'
    r'("(?:[^"\\]|\\.)*"?|\'(?:[^\'\\]|\\.)*\'?|[^\s&]+)'
)
# Explanation:
# (?i)                      # Case-insensitive mode
# (                         # ┌ Capture group 1: the prefix (key=)
#   (?<![a-z0-9])           # │ Not glued to a letter or digit
#   (?:SENSITIVE_NAMES)     # │ One of the sensitive names
#   \s*=\s*                 # │ Optional ws, '=', optional ws
#  |                        # ├ OR
#   sshpass\s+-p\s*         # │ Literal "sshpass -p" (1+ space before -p)
# )                         # └ End of capture group 1
# (                         # ┌ Capture group 2: the secret value, replaced
#   "(?:[^"\\]|\\.)*"?      # │ a double-quoted string as a whole, spaces and
#   |'(?:[^'\\]|\\.)*'?     # │ escaped quotes included; an unterminated one
#                           # │ runs to the end
#   |[^\s&]+                # │ or an unquoted value up to whitespace or '&'
# )
#
# A name that only starts with a sensitive word does not match, because the '='
# has to follow it directly: '--http-auth-file=/etc/x' keeps its path, which is
# not a secret and is what an admin needs to see.

SENSITIVE_URL_PATTERN = re.compile(
    r'(?i)([a-z][a-z0-9+.-]*://[^\s:/@]*:)\S{1,256}(@)(?=[^\s@/?#]*(?:[/?#\s]|$))'
)
# Matches the password half of a URL's userinfo, the form a credential takes when it
# travels inside a URL rather than next to a name:
#   http://user:secret123@proxy.example.com:3128
#   redis://:secret123@localhost
#   https://user:pa@ss/w#rd@host.example.com   (unencoded, as admins type it)
# Captures the prefix up to and including the colon (group 1) and the '@' (group 2).
# The password is any run of non-blank characters up to the last '@' that a host
# follows, so an unencoded '@', '/', '?' or '#' in it is covered. That '@' may also
# sit in a path or query, as in 'https://u:p@host/x?mail=a@example.com', or follow a
# port, as in 'https://registry.example.com:443/@scope/pkg'; the host or port is then
# masked as if it were a password. A port cannot be told from a password such as
# '2024#Winter' by its shape, and hiding too much is the lesser evil here.
# A URL without an '@' cannot carry userinfo, so a plain 'https://example.com:8443/x'
# is left alone, and so is a bare 'https://user@host' that names no password.
# The password is bounded at 256 characters: unbounded, a text with an '@' and many
# 'x://y:' in front of it took quadratic time, 2.5 s for 56 KB.

SENSITIVE_URL_FALLBACK_PATTERN = re.compile(
    r'(?i)([a-z][a-z0-9+.-]*://[^\s:/@]*:)[^/?#\n]*(@)'
)
# The fail-closed second pass behind SENSITIVE_URL_PATTERN, for the passwords its bound
# leaves out: one longer than 256 characters (a JWT as a basic-auth password) and one
# with a blank in it. It redacts from the colon up to the last '@' before the next '/',
# '?', '#' or line end. Every run starts after a '://' and stops at the next '/', which
# is at the latest the one of the following '://', so it stays linear. Where the first
# pass has already redacted, it only redacts the replacement again.

SENSITIVE_BARE_USERINFO_PATTERN = re.compile(
    r'(?i)(?:^|(?<=[\s"\x27(\[<,])|(?<=//))([^\s:/\\@"\x27=<>]+:)(?!//)'
    r'[^\s/\\@"\x27]{1,256}(@)'
    r'(?=(?!if\d|none\b)[a-z0-9.\[\]:-]+(?:[/?#\s"\x27),;]|$))'
)
# The userinfo of an address whose scheme is missing, misspelled or implied, which
# SENSITIVE_URL_PATTERN does not see because it wants `scheme://`:
#   usr:secret123@host.example.com/x
#   //usr:secret123@host.example.com/
# It has to start a word (or follow `//`), and it is the narrow form on purpose: no `/`,
# `\` or blank in the password, and what follows the `@` has to read like a host
# (letters, digits, dots, dashes, brackets, a port) up to the end, a `/`, `?`, `#`, a
# blank or a quote. That keeps what only looks alike: `dev:eth0@if5` and `lo@NONE` of
# `ip link`, `pkg-1.2.3:5@x86_64` of a package listing, `path:/var/lib/foo@bar` and
# `C:\Users\a@b`. A password holding one of the characters left out is found by the
# `scheme://` form.

SENSITIVE_HEADER_PATTERN = re.compile(
    r'(?i)(?<![a-z0-9-])((?:x-[a-z0-9-]*(?:token|key|secret|auth|password|passwd|session'
    r'|session-?id)|api-?key|private-token|job-token|session-?id)[ \t]*:[ \t]*)\S+'
)
SENSITIVE_COOKIE_PATTERN = re.compile(
    r'(?i)(?<![a-z0-9-])((?:set-)?cookie[ \t]*:[ \t]*)[^\r\n]+'
)
# An HTTP header that carries a secret, in the `Name: value` form of a request dump or a
# log line:
#   X-Auth-Token: abc123          X-Subject-Token, X-Redfish-Token, X-Api-Key, ...
#   Api-Key: abc123               Private-Token, Job-Token, X-Session-Id
#   Cookie: a=1; b=2              Set-Cookie: sid=abc123; Path=/
# Only these names, not every word that ends in `token`, so that a sentence such as
# "Invalid token: expired" and a header such as `Token-Type: Bearer` keep the part of the
# message that explains what is wrong. A cookie header is redacted to the end of the line:
# its pairs are not told apart, and the one that names a secret says nothing about the
# others. `Proxy-Authorization` is left to SENSITIVE_AUTH_PATTERN.

SENSITIVE_JSON_PATTERN = re.compile(
    rf'(?i)("(?:[^"\\]*[^a-z0-9"\\])?(?:{SENSITIVE_NAMES})"\s*:\s*")'
    r'(?:[^"\\]|\\.)*(")'
)
# Matches JSON-style sensitive fields like:
#   "password": "secret123"
#   "db_password" : "abc\"def"
# Captures the prefix (group 1) and the closing quote (group 2), replacing only the
# secret value between them, escaped quotes included.

SENSITIVE_MAPPING_PATTERN = re.compile(
    rf"(?i)('(?:[^'\\]*[^a-z0-9'\\])?(?:{SENSITIVE_NAMES})'\s*:\s*')"
    r"(?:[^'\\]|\\.)*(')"
)
# Same as SENSITIVE_JSON_PATTERN, but for the single-quoted form a Python mapping produces when
# it is interpolated into a message:
#   {'user': 'admin', 'password': 'secret123'}
# json.dumps() emits double quotes, repr() emits single ones, and an error message built with an
# f-string around a dict therefore escapes the double-quoted pattern above.

SENSITIVE_AUTH_PATTERN = re.compile(
    r'(?i)(Authorization:\s*(?:Bearer|Basic|Digest|Negotiate|NTLM|Token)\s+)[^\r\n]+'
)
# Matches HTTP Authorization headers like:
#   Authorization: Bearer abc123
#   Authorization: Basic dXNlcjpwYXNz
#   Authorization: Digest username="u", response="abc"
# The rest of the line is the credential, the scheme stays (`Digest` has commas).
# Captures the prefix (group 1), replacing the credential value.

SENSITIVE_ARGV_PATTERN = re.compile(
    r'(?i)((?:[\'"]sshpass[\'"]\s*,\s*[\'"]-p[\'"]'
    r'|[\'"]--(?:password|passwd|pass|token|secret|api[_-]?key|access[_-]?token'
    r'|http[_-]?auth)[\'"])'
    r'\s*,\s*[\'"])[^\'"]*([\'"])'
)
# Matches a credential that sits in its own element of a stringified argument list, the
# form an argv takes once it is interpolated into a message:
#   ['sshpass', '-p', 'secret123', 'ssh', '-p', '22', 'user@host']
#   ['restic', '--password', 'secret123']
# The plain "-p" is only redacted behind "sshpass", because "-p" is the port option for
# ssh and scp and redacting a port number would hide useful information for nothing.
# Long option names are unambiguous and are therefore matched on their own.
# Captures the prefix (group 1) and the closing quote (group 2), replacing the value
# between them.


def compile_regex(regex, key='', flags=0):
    """
    Return a compiled regex from a string or list of strings.

    Optionally, add a key qualifier or string to help identify the regex in case of an error.

    Parameters
    ----------
    regex : str or list
        A regex string or a list of regex strings to compile.
    key : str, optional
        A label or identifier string for better error messages. Defaults to ''.
    flags : int, optional
        Flags passed to `re.compile`, e.g. `re.IGNORECASE`. Defaults to `0`.

    Returns
    -------
    tuple or list of tuples
        - For a single regex string:
          `(True, compiled_regex)` on success, or `(False, error_message)` on failure.
        - For a list of regex strings:
          A list of such (success, result) tuples.

    Examples
    --------
    >>> compile_regex(r'^[a-z]+$')
    (True, re.compile('^[a-z]+$'))

    >>> compile_regex([r'^[a-z]+$', r'\\d+'])
    [(True, re.compile('^[a-z]+$')), (True, re.compile('\\d+'))]
    """

    def _compile(rgx):
        try:
            return True, re.compile(rgx, flags)
        except re.error as e:
            return (
                False,
                f'`{rgx}`{f" ({key})" if key else ""} contains one or more errors: {e}',
            )

    return (
        _compile(regex) if isinstance(regex, str) else [_compile(rgx) for rgx in regex]
    )


def exception2text(e):
    """
    Convert an exception into a concise, human-readable string.

    Produces the format `"ExceptionType: message"`. If the exception’s `__str__`
    is empty, it falls back to Python’s `traceback.format_exception_only()` to
    obtain a meaningful message. As a last resort, it returns `repr(e)` to avoid
    losing error context.

    Parameters
    ----------
    e : Exception
        The exception instance to stringify.

    Returns
    -------
    str
        A stable, readable string such as `"ValueError: invalid literal for int() with base 10: 'x'"`.

    Examples
    --------
    >>> try:
    ...     int('x')
    ... except Exception as exc:
    ...     exception2text(exc)
    "ValueError: invalid literal for int() with base 10: 'x'"

    >>> class EmptyStrError(Exception):
    ...     def __str__(self):
    ...         return ''
    >>> exception2text(EmptyStrError())
    'EmptyStrError: EmptyStrError'
    """
    try:
        msg = str(e)
        if not msg:
            # Some exceptions have empty __str__; use Python's formatter. Imported
            # here, not at module level, for the startup time (see `base.cu()`).
            import traceback

            msg = ''.join(traceback.format_exception_only(type(e), e)).strip()
        return f'{type(e).__name__}: {msg}'
    except Exception:
        # Absolute fallback
        return repr(e)


def extract_str(s, from_txt, to_txt, include_fromto=False, be_tolerant=True):
    """
    Extracts a substring from `s` that lies between the markers `from_txt` and `to_txt`.

    The extraction rules are:
      - If `from_txt` is not found in `s`, returns an empty string.
      - If `to_txt` is not found:
          - When `be_tolerant` is True (default):
              • If `include_fromto` is False: return substring from after `from_txt` to the end.
              • If `include_fromto` is True: return substring including `from_txt` to the end.
          - When `be_tolerant` is False: returns an empty string.
      - If both markers are found:
          - If `include_fromto` is False (default): return text between `from_txt` and `to_txt`.
          - If `include_fromto` is True: return text including `from_txt` and `to_txt`.

    Parameters
    ----------
    s : str
        The input string.
    from_txt : str
        The starting marker.
    to_txt : str
        The ending marker.
    include_fromto : bool, optional
        Whether to include the markers in the result.
        Defaults to False.
    be_tolerant : bool, optional
        Whether to return remaining string if `to_txt` isn't
        found. Defaults to True.

    Returns
    -------
    str
        The extracted substring, or an empty string if markers are missing
        (depending on tolerance).

    Examples
    --------
    >>> extract_str('abcde', 'x', 'y')
    ''

    >>> extract_str('abcde', 'b', 'x')
    'cde'

    >>> extract_str('abcde', 'b', 'b')
    'cde'

    >>> extract_str('abcde', 'b', 'x', include_fromto=True)
    'bcde'

    >>> extract_str('abcde', 'b', 'x', include_fromto=True, be_tolerant=False)
    ''

    >>> extract_str('abcde', 'b', 'd')
    'c'

    >>> extract_str('abcde', 'b', 'd', include_fromto=True)
    'bcd'

    >>> s = 'Time zone: UTC (UTC,+0000)\\nSystem clock synchronized: yes\\n  NTP service: active\\n'
    >>> extract_str(s, 'System clock synchronized: ', '\\n', include_fromto=True)
    'System clock synchronized: yes\\n'
    """
    pos1 = s.find(from_txt)
    if pos1 == -1:
        return ''

    start = pos1 if include_fromto else pos1 + len(from_txt)
    pos2 = s.find(to_txt, start)

    if pos2 != -1:
        end = pos2 + len(to_txt) if include_fromto else pos2
        return s[start:end]
    if not be_tolerant:
        return ''
    if include_fromto:
        return s[pos1:]
    return s[pos1 + len(from_txt) :]


def filtered_out(what, names, filters, limit=3):
    """
    Build the sentence for a run whose filters dropped every item.

    Such a run reports nothing, so the one line it prints has to say that the items
    exist, a few of their names and which filter dropped them. Otherwise the reader
    cannot tell a filter from a check that found nothing, nor see what is hidden
    without a second run.

    Parameters
    ----------
    what : str
        How many items there are and where, e.g. `'2 holds on this host'`.
    names : list
        The names of the items. They are sorted, deduplicated, put on one line and
        cut to 40 characters each. An empty list leaves the names out.
    filters : list
        `(parameter, value)` tuples of the filter parameters the caller offers, e.g.
        `[('--match', args.MATCH), ('--ignore', args.IGNORE)]`. Only those with a
        value that is true are named; if none is, all of them are.
    limit : int, optional
        How many names to print before `...`; `0` or less leaves the names out.
        Defaults to `3`.

    Returns
    -------
    str
        The sentence, ending in a period.

    Examples
    --------
    >>> filtered_out(
    ...     '2 holds on this host',
    ...     ['curl', 'bash'],
    ...     [('--match', []), ('--ignore', ['.'])],
    ... )
    '2 holds on this host (bash, curl), filtered out by `--ignore`.'

    >>> filtered_out(
    ...     '9 volumes', ['d', 'c', 'b', 'a'], [('--match', ['x']), ('--ignore', ['y'])]
    ... )
    '9 volumes (a, b, c, ...), filtered out by `--match` or `--ignore`.'

    >>> filtered_out('3 mounts', [], [('--match', None), ('--ignore', None)])
    '3 mounts, filtered out by `--match` or `--ignore`.'
    """
    try:
        limit = max(int(limit), 0)
    except (TypeError, ValueError):
        limit = 3
    unique = sorted({shorten(' '.join(str(name).split()), 40) for name in names or []})
    unique = [name for name in unique if name]
    shown = shorten_list(unique, head=limit, tail=0)
    given = [parameter for parameter, value in filters if value]
    if not given:
        given = [parameter for parameter, _ in filters]
    sentence = str(what)
    if shown and limit:
        sentence += f' ({", ".join(shown)})'
    if given:
        sentence += ', filtered out by ' + ' or '.join(f'`{item}`' for item in given)
    else:
        sentence += ', filtered out'
    return sentence + '.'


def is_wanted(names, match=None, ignore=None):
    """
    Tell whether an item passes the `--match` and `--ignore` filters of a check.

    `--match` includes and is applied first, `--ignore` excludes and wins: an item hit
    by `--ignore` is dropped even if it also matches `--match`. An empty or missing
    filter does not filter. The expressions are searched for, not matched from the
    start, so a caller that wants the whole name anchors them with `^` and `$`.

    An item may go by several names, such as a device path and its short name. Then
    one name matching `--match` is enough to keep the item, and one name matching
    `--ignore` is enough to drop it.

    Parameters
    ----------
    names : str or list or set or tuple
        The name of the item, or all the names it goes by. A name that is `None`
        counts as an empty string, anything else that is not a string is converted.
    match : list, optional
        Compiled regular expressions, as `compile_regex()` returns them, of which at
        least one has to hit. Defaults to `None` (keep everything).
    ignore : list, optional
        Compiled regular expressions of which none may hit. Defaults to `None` (drop
        nothing).

    Returns
    -------
    bool
        True if the item is to be kept.

    Examples
    --------
    >>> match = [re.compile('^web')]
    >>> ignore = [re.compile('02$')]
    >>> is_wanted('web01', match, ignore)
    True
    >>> is_wanted('web02', match, ignore)
    False
    >>> is_wanted('db01', match, ignore)
    False
    >>> is_wanted(('/dev/sda', 'sda'), ignore=[re.compile('^sda$')])
    False
    >>> is_wanted('anything')
    True
    """
    if not isinstance(names, (list, set, tuple)):
        names = (names,)
    names = ['' if name is None else to_text(name) for name in names]
    if match and not any(regex.search(name) for regex in match for name in names):
        return False
    return not any(regex.search(name) for regex in ignore or () for name in names)


def match_regex(regex, string, key=''):
    """
    Match a regex on a string.

    Optionally, add a key qualifier or string to help identify the regex in case of an error.

    Parameters
    ----------
    regex : str
        The regular expression pattern to match.
    string : str
        The string to apply the regex match on.
    key : str, optional
        An optional label or identifier for better error messages.
        Defaults to ''.

    Returns
    -------
    tuple
        - On success: (True, match_object)
        - On regex error: (False, error_message)

    Examples
    --------
    >>> match_regex(r'^abc$', 'abc')
    (True, <re.Match object>)

    >>> match_regex(r'[', 'text', key='example')
    (False, '`[` contains one or more errors:  (example)')
    """
    try:
        return True, re.match(regex, string)
    except re.error as e:
        key_str = f' ({key})' if key else ''
        return False, f'`{regex}` contains one or more errors:{key_str} {e}'


def mltext2array(_input, skip_header=False, sort_key=-1):
    """
    Convert multi-line text into an array (list of lists), splitting by whitespace.

    Allows optional skipping of the first line (as header) and sorting by a specific column.

    Parameters
    ----------
    _input : str
        The multi-line input text to process.
    skip_header : bool, optional
        If True, skip the first line. Defaults to False.
    sort_key : int, optional
        Index of the column to sort by. Set to -1 to disable sorting.
        Defaults to -1.

    Returns
    -------
    list of list
        A list where each inner list represents a line split by whitespace.

    Examples
    --------
    >>> s = '1662130953 timedatex\\n1662130757 python3-pip-wheel\\n1662130975 python3-dateutil'

    >>> mltext2array(s, skip_header=False, sort_key=0)
    [['1662130757', 'python3-pip-wheel'], ['1662130953', 'timedatex'], ['1662130975', 'python3-dateutil']]

    >>> mltext2array(s, skip_header=False, sort_key=1)
    [['1662130975', 'python3-dateutil'], ['1662130757', 'python3-pip-wheel'], ['1662130953', 'timedatex']]
    """
    lines = _input.strip().splitlines()
    if skip_header:
        lines = lines[1:]
    result = [line.split() for line in lines]
    if sort_key != -1:
        result.sort(key=operator.itemgetter(sort_key))
    return result


def multi_replace(text, replacements):
    """
    Replace all occurrences in a string based on the provided mapping.

    Parameters
    ----------
    text : str
        The input text in which to perform replacements.
    replacements : dict
        A dictionary where each key is a substring to replace,
        and each value is its replacement.

    Returns
    -------
    str
        The text after all replacements have been applied.

    Examples
    --------
    >>> multi_replace('Hello World!', {'Hello': 'Hi', 'World': 'Universe'})
    'Hi Universe!'
    """
    for old, new in replacements.items():
        text = text.replace(old, str(new))
    return text


def pluralize(noun, value, suffix='s'):
    """
    Returns a plural suffix if the value is not 1. By default, 's' is used as the suffix.

    Based on:
    https://kite.com/python/docs/django.template.defaultfilters.pluralize

    Parameters
    ----------
    noun : str
        The base noun to pluralize.
    value : int
        The numeric value to determine singular or plural form.
    suffix : str, optional
        - If a simple string (e.g., `'s'` or `'es'`), it is appended when plural.
        - If a comma-separated string (e.g., `'y,ies'`), the first part is used for singular, the
          second for plural.
        Defaults to `'s'`.

    Returns
    -------
    str
        The correctly pluralized word.

    Examples
    --------
    >>> pluralize('vote', 0)
    'votes'

    >>> pluralize('vote', 1)
    'vote'

    >>> pluralize('vote', 2)
    'votes'

    If a specific suffix is provided:

    >>> pluralize('class', 0, 'es')
    'classes'

    >>> pluralize('class', 1, 'es')
    'class'

    >>> pluralize('class', 2, 'es')
    'classes'

    If the suffix contains a comma (singular,plural forms):

    >>> pluralize('cand', 0, 'y,ies')
    'candies'

    >>> pluralize('cand', 1, 'y,ies')
    'candy'

    >>> pluralize('cand', 2, 'y,ies')
    'candies'

    >>> pluralize('', 1, 'is,are')
    'is'

    >>> pluralize('', 2, 'is,are')
    'are'
    """
    if ',' in suffix:
        singular, plural = (s.strip() for s in suffix.split(',', 1))
        return f'{noun}{singular}' if int(value) == 1 else f'{noun}{plural}'
    return noun if int(value) == 1 else f'{noun}{suffix}'


# Short names that are a secret in a query string (`?auth=abc123`) and a counter in a log
# line: Postfix's `ehlo=1 auth=0/1 quit=1` is the statistics of a session, and a plain
# number or a pair of them (`0/1`) is no credential.
_COUNTER_NAME_PATTERN = re.compile(r'(?i)(?:^|[^a-z0-9_-])(?:auth|pw|sid|sig)\s*=\s*$')
_COUNTER_VALUE_PATTERN = re.compile(r'\d+(?:/\d+)?')


def _redact_field(match, replacement):
    """Replace the value of a `name=value` match, keeping the quotes of a quoted one.
    A counter (`auth=0/1`) under a short name is left as it is."""
    value = match.group(2)
    if _COUNTER_NAME_PATTERN.search(
        match.group(1)
    ) and _COUNTER_VALUE_PATTERN.fullmatch(value):
        return match.group(0)
    quote = value[0] if value[0] in '"\'' else ''
    return f'{match.group(1)}{quote}{replacement}{quote}'


def sanitize_sensitive_data(msg, replacement='******'):
    """
    Redact sensitive information such as passwords, tokens, and keys from a message string.

    This function searches for common sensitive fields in the input text (e.g., 'password',
    'token', 'key') and replaces their values with asterisks or a custom string to prevent
    accidental exposure.

    Parameters
    ----------
    msg : str or any
        The input message that may contain sensitive data.
        If not a string, it is returned unchanged.
    replacement : str, optional
        The string to replace sensitive values with.
        Defaults to '******'.

    Returns
    -------
    str or original type
        The sanitized string with sensitive values redacted,
        or the original object if it is not a string.

    Notes
    -----
    - Matching is case-insensitive and tolerant of whitespace around '='.
    - Only parameters in the format key=value are sanitized.
    - Fields sanitized: 'password', 'passwd', 'pass', 'token', 'key', 'secret', 'api-key',
      'access_token', 'http-auth', and similar variants.
    - A credential that sits in its own element of a stringified argument list is
      redacted too, which is the shape an argv takes in an error message.
    - A credential carried inside a URL's userinfo is redacted as well, which is how
      a proxy or a repository address smuggles one past a name-based match, also when
      the scheme is missing (`usr:secret@host/x`, `//usr:secret@host/`).
    - An HTTP header that carries a secret (`X-Auth-Token`, `X-Api-Key`, `Api-Key`,
      `Cookie`, `Set-Cookie`, `Proxy-Authorization`, ...) is redacted in the `Name: value`
      form, and its name in a JSON or dictionary dump as well.
    - Query parameters a service uses for a secret (`pw`, `auth`, `sig`, `sid`, ...) are
      redacted alongside `password` and `token`.
    - A name that merely starts with a sensitive word keeps its value, so an option
      naming a credential *file* still shows the path an admin needs to see.

    Examples
    --------
    >>> sanitize_sensitive_data('user=admin&password=secret123')
    'user=admin&password=******'

    >>> sanitize_sensitive_data(
    ...     'Authorization token=abcde12345', replacement='REDACTED'
    ... )
    'Authorization token=REDACTED'

    >>> sanitize_sensitive_data('api_key = xyz987')
    'api_key = ******'

    >>> sanitize_sensitive_data('--http-auth=admin:linuxfabrik')
    '--http-auth=******'

    >>> sanitize_sensitive_data('--proxy=http://admin:linuxfabrik@192.0.2.1:3128')
    '--proxy=http://admin:******@192.0.2.1:3128'
    """
    if not isinstance(msg, str):
        return msg
    # The URL form runs first: its password is not preceded by a sensitive name, so a
    # later name-based pass would leave it untouched.
    # The two costly patterns are skipped when the text lacks what either of them needs
    # to match. The checks are exact (every match contains one of these substrings), so
    # nothing is ever left unredacted, but a table of several KB without an `=` is
    # sanitized ten times faster.
    if '://' in msg and '@' in msg:
        msg = SENSITIVE_URL_PATTERN.sub(rf'\1{replacement}\2', msg)
        msg = SENSITIVE_URL_FALLBACK_PATTERN.sub(rf'\1{replacement}\2', msg)
    if ':' in msg and '@' in msg:
        msg = SENSITIVE_BARE_USERINFO_PATTERN.sub(rf'\1{replacement}\2', msg)
    if ':' in msg:
        # before the key=value pass: that one redacts the value of a cookie called
        # `sessionid` and takes the `;` with it, which cuts the chain of the pairs behind
        msg = SENSITIVE_COOKIE_PATTERN.sub(rf'\1{replacement}', msg)
        msg = SENSITIVE_HEADER_PATTERN.sub(rf'\1{replacement}', msg)
    if '=' in msg or '-p' in msg or '-P' in msg:
        msg = SENSITIVE_FIELDS_PATTERN.sub(
            lambda match: _redact_field(match, replacement), msg
        )
    msg = SENSITIVE_JSON_PATTERN.sub(rf'\1{replacement}\2', msg)
    msg = SENSITIVE_MAPPING_PATTERN.sub(rf'\1{replacement}\2', msg)
    msg = SENSITIVE_AUTH_PATTERN.sub(rf'\1{replacement}', msg)
    msg = SENSITIVE_ARGV_PATTERN.sub(rf'\1{replacement}\2', msg)
    return msg


def shorten(text, max_len, ellipsis='...'):
    """
    Shorten a string for display, keeping its head and its tail.

    Cuts out of the middle rather than off the end, so two values that differ only in
    their tail stay distinguishable. Meant for text that goes into a fixed-width column,
    where one long value would otherwise widen the whole table: a list of names, a
    command line, an identifier.

    Parameters
    ----------
    text : str
        The string to shorten.
    max_len : int
        Maximum length of the result, including the marker.
    ellipsis : str, optional
        The marker put in place of what was cut.
        Defaults to `'...'`, plain ASCII, so it renders in a monospace table on any
        terminal and survives any transport.

    Returns
    -------
    str
        The shortened string, or the original when it already fits. A `max_len`
        too small to hold the marker yields a plain head-truncation, since a result
        consisting only of a marker would carry no information.

    Examples
    --------
    >>> shorten('alice, bob, carol, dave, erin, frank', 20)
    'alice, b...in, frank'

    >>> shorten('short enough', 40)
    'short enough'
    """
    if not text or len(text) <= max_len:
        return text
    keep = max_len - len(ellipsis)
    if keep <= 0:
        return text[:max_len]
    head_len = keep // 2
    tail_len = keep - head_len
    return f'{text[:head_len]}{ellipsis}{text[-tail_len:]}'


def shorten_list(items, head=5, tail=5):
    """
    Collapse a long list to its head, an ellipsis and its tail.

    Meant for a list of names that goes into a message: the first few and the last few
    say what kind of thing is in it and how it is sorted, while the hundreds in between
    only push the rest of the message off the screen. The count belongs next to it, so
    the reader knows how much was left out.

    Parameters
    ----------
    items : list
        The items to collapse.
    head : int, optional
        How many items to keep at the front. Defaults to `5`.
    tail : int, optional
        How many items to keep at the end. Defaults to `5`.

    Returns
    -------
    list
        The collapsed list, with the string `'...'` in place of what was left
        out, or the original list when it is short enough to be printed whole. The
        original is never modified.

    Examples
    --------
    >>> shorten_list([1, 2, 3], head=1, tail=1)
    [1, '...', 3]

    >>> shorten_list([1, 2], head=1, tail=1)
    [1, 2]
    """
    if head < 0 or tail < 0:
        return list(items)
    if len(items) > head + tail:
        return [*items[:head], '...', *items[len(items) - tail :]]
    return list(items)


def strip_ansi(text):
    """
    Remove ANSI escape sequences from text.

    Many command line tools colorize their output whenever they run on a terminal, and
    a good number of them do so unconditionally, whether or not the receiving end is one.
    The sequences carry no information for a caller that parses the text, and they break
    any comparison, regex or column alignment done on it, so they are stripped before the
    text is examined or printed.

    Parameters
    ----------
    text : str or any
        The text to clean. Anything that is not a string is
        returned unchanged, which keeps the function usable in a chain that also handles
        `None` and numbers.

    Returns
    -------
    str or original type
        The text without escape sequences, or the object
        itself if it was not a string.

    Notes
    -----
    - Matches the whole CSI family (`ESC [ ... final-byte`), not just the color codes.
      Cursor movement, line erasure and similar sequences show up in progress indicators
      and would otherwise survive a color-only filter.
    - Also removes the two-character escapes (`ESC` followed by a single byte) and the
      string-terminated sequences OSC, DCS, SOS, PM and APC, so a window title or a
      hyperlink emitted alongside the payload does not end up in the result either.
    - The same logical color often arrives in different spellings (`ESC[32m` and
      `ESC[0;32m` are both green). Matching the family rather than a list of known
      sequences is what makes the function independent of how the source spells them.

    Examples
    --------
    >>> strip_ansi('[\\x1b[0;32mOK\\x1b[0m]    Database Connected')
    '[OK]    Database Connected'

    >>> strip_ansi('\\x1b[0DStatus: 50/100')
    'Status: 50/100'

    >>> strip_ansi('no escapes here')
    'no escapes here'

    >>> strip_ansi(None) is None
    True
    """
    if not isinstance(text, str):
        return text
    return ANSI_ESCAPE_PATTERN.sub('', text)


# `to_bytes` and `to_text` below are an extraction of Ansible's text converters
# with the object-oriented and typing scaffolding stripped for our Python 3.9+
# use-case. Look here if upstream behaviour ever needs to be re-checked or synced:
#   ansible/lib/ansible/module_utils/common/text/converters.py  (to_bytes, to_text)
#
# Original under the Simplified BSD License, (c) 2016 Toshio Kuratomi / Ansible
# project. Deliberate omissions vs. upstream: the Python 2 fallback for when the
# `surrogateescape` error handler is unavailable (it always is on Python 3), and
# the str() -> repr() -> empty UnicodeError guard in the `simplerepr` path
# (irrelevant for the command output and numbers we convert). Deliberate addition
# vs. upstream: to_text() accepts the extra `errors='strict_or_latin1'` token that
# retries the whole input as Latin-1 on a decode error (Linuxfabrik/lib#256).
def to_bytes(obj, encoding='utf-8', errors=None, nonstring='simplerepr'):
    """
    Convert an object to a byte string.

    If `obj` is already `bytes`, it is returned unchanged. If it
    is a `str`, it is encoded. Otherwise the `nonstring` strategy
    decides what happens.

    Parameters
    ----------
    obj : any
        The object to convert.
    encoding : str, optional
        Encoding to use.
        Defaults to `'utf-8'`.
    errors : str, optional
        Error handler for encoding.
        Surrogate-related strategies (`surrogate_or_strict`,
        `surrogate_or_replace`, `surrogate_then_replace`, or
        `None`) are mapped to `'surrogateescape'`.
        Defaults to `None`.
    nonstring : str, optional
        Strategy for non-string
        objects:

        - `simplerepr`: Convert via `str(obj)`, then encode.
        - `empty`: Return `b''`.
        - `passthru`: Return `obj` unchanged.
        - `strict`: Raise a `TypeError`.
        Defaults to `'simplerepr'`.

    Returns
    -------
    bytes or other type
        A byte string, or the
        original object if `nonstring='passthru'`.

    Examples
    --------
    >>> to_bytes('hello')
    b'hello'

    >>> to_bytes(1234)
    b'1234'

    >>> to_bytes('abc', encoding='latin-1')
    b'abc'

    >>> to_bytes(None, nonstring='empty')
    b''
    """
    if isinstance(obj, bytes):
        return obj

    original_errors = errors
    if errors in _SURROGATE_ERRORS:
        errors = 'surrogateescape'

    if isinstance(obj, str):
        try:
            return obj.encode(encoding, errors)
        except UnicodeEncodeError:
            if original_errors in (None, 'surrogate_then_replace'):
                return (
                    obj.encode(
                        'utf-8',
                        'surrogateescape',
                    )
                    .decode(
                        'utf-8',
                        'replace',
                    )
                    .encode(encoding, 'replace')
                )
            raise

    if nonstring == 'simplerepr':
        return str(obj).encode(encoding, errors)
    if nonstring == 'passthru':
        return obj
    if nonstring == 'empty':
        return b''
    if nonstring == 'strict':
        raise TypeError('obj must be a string type')
    raise TypeError(f"Invalid value {nonstring!r} for to_bytes' nonstring parameter")


def to_text(obj, encoding='utf-8', errors=None, nonstring='simplerepr'):
    """
    Convert an object to a text (unicode) string.

    If `obj` is already a `str`, it is returned unchanged. If it
    is `bytes`, it is decoded. Otherwise the `nonstring` strategy
    decides what happens.

    Parameters
    ----------
    obj : any
        The object to convert.
    encoding : str, optional
        Encoding to use when
        decoding byte strings. Defaults to `'utf-8'`.
    errors : str, optional
        Error handler for decoding.
        Surrogate-related strategies (`surrogate_or_strict`,
        `surrogate_or_replace`, `surrogate_then_replace`, or
        `None`) are mapped to `'surrogateescape'`. The special value
        `'strict_or_latin1'` decodes with `encoding` and, on any
        invalid byte, retries the whole input as Latin-1 instead of
        raising. Prefer it over `'surrogateescape'` whenever the
        result is later re-encoded for output (for example printed to
        stdout): `'surrogateescape'` maps an invalid byte to a lone
        surrogate that decodes fine but raises `UnicodeEncodeError` at
        the re-encode, whereas Latin-1 maps to real scalars that
        survive the round trip.
        Defaults to `None`.
    nonstring : str, optional
        Strategy for non-string
        objects:

        - `simplerepr`: Convert via `str(obj)`.
        - `empty`: Return `''`.
        - `passthru`: Return `obj` unchanged.
        - `strict`: Raise a `TypeError`.
        Defaults to `'simplerepr'`.

    Returns
    -------
    str or other type
        A text string, or the original
        object if `nonstring='passthru'`.

    Examples
    --------
    >>> to_text(b'hello')
    'hello'

    >>> to_text('already text')
    'already text'

    >>> to_text(1234)
    '1234'

    >>> to_text(None, nonstring='empty')
    ''
    """
    if isinstance(obj, str):
        return obj

    if isinstance(obj, bytes):
        if errors == 'strict_or_latin1':
            # Try the expected codec, fall back to Latin-1 on any invalid byte.
            # Latin-1 maps every byte 0x00-0xFF one-to-one to a real Unicode scalar,
            # so it never fails and, unlike 'surrogateescape', re-encodes cleanly when
            # the caller later writes the text to stdout (Linuxfabrik/lib#256).
            try:
                return obj.decode(encoding)
            except UnicodeDecodeError:
                return obj.decode('latin-1')
        if errors in _SURROGATE_ERRORS:
            errors = 'surrogateescape'
        return obj.decode(encoding, errors)

    if nonstring == 'simplerepr':
        return str(obj)
    if nonstring == 'passthru':
        return obj
    if nonstring == 'empty':
        return ''
    if nonstring == 'strict':
        raise TypeError('obj must be a string type')
    raise TypeError(f"Invalid value {nonstring!r} for to_text's nonstring parameter")


def unescape(obj, keys=None):
    """
    Resolve HTML character references in text that is meant to be read, not rendered.

    Some sources hand out plain text with its punctuation encoded as HTML character
    references, for example `&#40;` for an opening parenthesis or `&#39;` for an apostrophe.
    Printed unresolved, a hardware model reads as `Expansion Module&#40;24 Cores&#41;` instead
    of `Expansion Module(24 Cores)`.

    Parameters
    ----------
    obj : str, dict or any
        A string to resolve, or a mapping whose values are resolved in place of a copy.
        Anything else is returned unchanged, so a consumer can hand a field through without
        first checking what it holds.
    keys : iterable of str, optional
        For a mapping, the keys to resolve. `None` resolves every string value. Naming the
        keys keeps the resolution off identifiers and serialised payloads, where an ampersand
        may be part of the value rather than the start of a reference.

    Returns
    -------
    str, dict or the input unchanged
        A resolved string, a new mapping with the selected values resolved, or the input.

    Notes
    -----
    - A mapping is copied rather than modified, so the caller's source data keeps its
      original values and can still be compared against what the source sent.
    - Text without a `&` is returned as it is. `html.unescape()` also rewrites bare
      ampersand sequences that were never meant as references, so it is worth not calling
      it on text that cannot contain one.

    Examples
    --------
    >>> unescape('Expansion Module&#40;24 Cores&#41;')
    'Expansion Module(24 Cores)'

    >>> unescape({'MODEL': 'Board&#40;2*8G&#41;', 'ID': '0'}, keys=('MODEL',))
    {'MODEL': 'Board(2*8G)', 'ID': '0'}

    >>> unescape(None) is None
    True
    """
    if isinstance(obj, str):
        return html.unescape(obj) if '&' in obj else obj

    if isinstance(obj, dict):
        resolved = dict(obj)
        for key in obj if keys is None else keys:
            value = resolved.get(key)
            if isinstance(value, str):
                resolved[key] = unescape(value)
        return resolved

    return obj


def uniq(string):
    """
    Removes duplicate words from a string (only the second and further duplicates).

    The original sequence of the words is preserved.

    Parameters
    ----------
    string : str
        The input string containing words.

    Returns
    -------
    str
        A string with duplicate words removed, preserving the original order.

    Examples
    --------
    >>> uniq('This is a test. This is a second test. And this is a third test.')
    'This is a test. second And this third'
    """
    words = string.split()
    seen = set()
    return ' '.join(w for w in words if not (w in seen or seen.add(w)))


to_native = to_text
