"""Verify an independently obtained completed object against a P4 manifest.

Supply a backend-issued HTTPS GET URL in a local file, or a server-exported
object. This tool does not invent a download endpoint or reuse PUT signatures.
"""
import argparse
import hashlib
import json
from pathlib import Path
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("redirect refused; obtain a GET URL for the final object")


def verify(stream, expected_size, expected_sha):
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = stream.read(min(65536, expected_size - size + 1))
        if not chunk:
            break
        size += len(chunk)
        digest.update(chunk)
        if size > expected_size:
            raise ValueError("object is larger than manifest fileSize")
    actual = digest.hexdigest()
    return dict(bytes=size, sha256=actual,
                passed=size == expected_size and actual == expected_sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--url-file', type=Path, help='UTF-8 file containing an authorized presigned HTTPS GET URL')
    source.add_argument('--object-file', type=Path, help='independently exported server object')
    parser.add_argument('--report', type=Path, required=True, help='new evidence JSON; never contains signed URL')
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_text(encoding='utf-8-sig'))
        size, sha = manifest['fileSize'], manifest['sha256']
        if type(size) is not int or not 0 < size <= 0x7fffffff:
            raise ValueError('invalid manifest fileSize')
        if not isinstance(sha, str) or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
            raise ValueError('invalid manifest sha256')
        if args.report.exists():
            raise ValueError('report already exists')
        if args.object_file:
            with args.object_file.open('rb') as stream:
                result = verify(stream, size, sha)
            origin = 'operator-supplied server export'
        else:
            url = args.url_file.read_text(encoding='utf-8-sig').strip()
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
                raise ValueError('expected an HTTPS GET URL without userinfo or fragment')
            opener = urllib.request.build_opener(
                NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
            request = urllib.request.Request(url, headers={'Accept-Encoding': 'identity'}, method='GET')
            with opener.open(request, timeout=60) as response:
                if response.status != 200 or response.headers.get('Content-Encoding', 'identity') != 'identity':
                    raise ValueError('expected complete, unencoded HTTP 200 object')
                result = verify(response, size, sha)
            origin = 'authorized HTTPS GET, TLS verified'
        result.update(localFileId=manifest['localFileId'], source=origin,
                      expected_bytes=size, expected_sha256=sha,
                      object_identity='GET URL / export must be mapped to this localFileId by backend')
        with args.report.open('x', encoding='utf-8') as output:
            json.dump(result, output, indent=2)
            output.write('\n')
        print(json.dumps(result))
        return 0 if result['passed'] else 1
    except urllib.error.HTTPError as error:
        print('GET failed: HTTP %d (signed URL omitted)' % error.code, file=sys.stderr)
    except urllib.error.URLError:
        print('GET failed: connection or TLS error (signed URL omitted)', file=sys.stderr)
    except (OSError, ValueError, KeyError) as error:
        print('Verification failed: %s' % error, file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
