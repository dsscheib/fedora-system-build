#!/usr/bin/python3
"""Check active enterprise policies with real Firefox sessions and disposable profiles."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time

import yaml

ROOT = Path(__file__).resolve().parents[1]


def rpc(stream, operation=None, arguments=None, ident=0):
    if operation:
        payload = json.dumps([0, ident, operation, arguments or {}]).encode()
        stream.write(str(len(payload)).encode() + b':' + payload)
    digits = b''
    while (byte := stream.read(1)) != b':':
        if not byte or not byte.isdigit() or len(digits) >= 10:
            raise ValueError('Invalid Marionette message length')
        digits += byte
    reply = json.loads(stream.read(int(digits)))
    if not operation:
        return reply
    kind, request, err, value = reply
    if kind != 1 or request != ident or err:
        raise RuntimeError(f'Firefox read-only policy probe failed: {operation}: {err}')
    return value


def installed_extension_ids(policies):
    return sorted(key for key, settings in policies.get('ExtensionSettings', {}).items()
                  if key != '*' and settings.get('installation_mode') in {'normal_installed', 'force_installed'})


def check(binary, policies, *, graphical=False, timeout=90):
    with tempfile.TemporaryDirectory(prefix='firefox-policy-test-') as tmp:
        root = Path(tmp)
        profile = root / 'profile'
        profile.mkdir()
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        (profile / 'user.js').write_text(f'user_pref("marionette.port", {port});\n'
                                       'user_pref("browser.shell.checkDefaultBrowser", false);\n')
        opts = [] if graphical else ['--headless']
        with (root / 'firefox.log').open('wb') as log, subprocess.Popen(
            [binary, *opts, '--no-remote', '--marionette', '--profile', profile, '-remote-allow-system-access'],
            stdout=log, stderr=log, env={**os.environ, 'MOZ_REMOTE_ALLOW_SYSTEM_ACCESS': '1'}
        ) as process:
            try:
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    try:
                        conn = socket.create_connection(('127.0.0.1', port), timeout=0.25)
                        break
                    except OSError:
                        if process.poll() is not None:
                            raise RuntimeError((root / 'firefox.log').read_text(errors='replace'))
                        time.sleep(0.2)
                else:
                    raise RuntimeError('Firefox Marionette did not start')
                with conn, conn.makefile('rwb', buffering=0) as stream:
                    try:
                        conn.settimeout(max(0.001, deadline - time.monotonic()))
                        rpc(stream)
                        conn.settimeout(max(0.001, deadline - time.monotonic()))
                        rpc(stream, 'WebDriver:NewSession', {'capabilities': {'alwaysMatch': {}}}, 1)
                    except TimeoutError as exc:
                        raise RuntimeError(f'{binary} did not finish the Marionette startup in {timeout} seconds') from exc
                    conn.settimeout(timeout)
                    rpc(stream, 'Marionette:SetContext', {'value': 'chrome'}, 2)
                    observed = rpc(
                        stream, 'WebDriver:ExecuteScript',
                        {'script': """
                            return {
                              names: Object.keys(Services.policies.getActivePolicies()),
                              gpc: Services.prefs.getBoolPref("privacy.globalprivacycontrol.enabled"),
                              gpcLocked: Services.prefs.prefIsLocked("privacy.globalprivacycontrol.enabled"),
                              telemetryUpload: Services.prefs.getBoolPref("datareporting.healthreport.uploadEnabled", false),
                              errors: Services.console.getMessageArray().map(message => message.message)
                                      .filter(message => message && /Enterprise Policies.*error/i.test(message))
                            };
                        """, 'args': []}, 3
                    )['value']
                    missing = set(policies) - set(observed['names'])
                    if missing or not observed['gpc'] or not observed['gpcLocked'] or observed['telemetryUpload']:
                        raise RuntimeError(f'{binary} policy mismatch: {sorted(missing)}; observed {observed}')
                    if observed['errors']:
                        raise RuntimeError(f"{binary} reported policy errors: {observed['errors']}")
                    extensions = installed_extension_ids(policies)
                    ident = 4
                    if extensions:
                        deadline = time.monotonic() + timeout
                        while True:
                            conn.settimeout(max(0.001, deadline - time.monotonic()))
                            pending = rpc(stream, 'WebDriver:ExecuteScript', {
                                'script': 'return arguments[0].filter(id => !WebExtensionPolicy.getByID(id)?.active);',
                                'args': [extensions],
                            }, ident)['value']
                            ident += 1
                            if not pending:
                                break
                            if time.monotonic() >= deadline:
                                raise RuntimeError(f'{binary} policy extensions did not activate: {pending}')
                            time.sleep(1)
                        conn.settimeout(timeout)
                    rpc(stream, 'WebDriver:DeleteSession', {}, ident)
                print(f'{binary}: {len(policies)} active policies, GPC locked on, telemetry upload off')
                if extensions:
                    print(f'{binary}: active policy-installed extensions {", ".join(extensions)}')
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(10)
                    except subprocess.TimeoutExpired:
                        process.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--graphical', action='store_true', help='use the current desktop session')
    parser.add_argument('--timeout', type=int, default=90,
                        help='maximum seconds for each startup and policy-extension check')
    parser.add_argument('binaries', nargs='+')
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error('--timeout must be positive')
    policies = yaml.safe_load((ROOT / 'ansible/group_vars/all/00-defaults.yml').read_text())['firefox_policies']
    for binary in args.binaries:
        check(binary, policies, graphical=args.graphical, timeout=args.timeout)


if __name__ == '__main__':
    main()
