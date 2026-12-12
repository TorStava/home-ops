// Exercise the deployed njs handler with synthetic upstream responses, offline.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {beforeEach, test} from 'node:test';

const source = readFileSync('kubernetes/apps/runner-cache/zot/app/pull.js', 'utf8');
const {default: pull} = await import('data:text/javascript,' + encodeURIComponent(source));
const digest = 'sha256:' + 'a'.repeat(64);
const requests = [];
let grantStatus, objectStatus, manifestDigest, grantBody;
let grants = 0;
const otherDigest = 'sha256:' + 'b'.repeat(64);

beforeEach(() => {
    grantStatus = objectStatus = 200;
    manifestDigest = digest;
    grantBody = null;
    requests.length = 0;
});

globalThis.ngx = {
    async fetch(url, options) {
        requests.push(url);
        if (url.includes('/token?') || url.includes('/auth?')) {
            assert.equal(options, undefined);
            grants++;
            return Response.json(grantBody ?? {token: 'grant-' + grants}, {status: grantStatus});
        }
        assert.equal(options.method, 'HEAD');
        if (url.includes('RUNNERS_GHCR_DOMAIN')) {
            assert.equal(options.headers.Authorization, 'Bearer grant-' + grants);
        }
        return new Response(null, {
            status: objectStatus,
            headers: manifestDigest ? {'Docker-Content-Digest': manifestDigest} : {},
        });
    },
};

async function request(uri, port = '5001', method = 'GET', headersIn = {}) {
    let result;
    await pull.handle({
        uri, method, headersIn,
        variables: {request_uri: uri, server_port: port},
        return(code) { result = code; },
        internalRedirect(path) { result = path; },
    });
    return result;
}

test('one anonymous origin per prefix, including unprefixed Hub', async () => {
    for (const [prefix, key] of [['ghcr', 'GHCR'], ['quay', 'QUAY'], ['mcr', 'MCR'], ['docker', 'CACHE_DOCKER']]) {
        const hub = prefix === 'docker';
        const repo = 'team/image/manifests/';
        assert.equal(await request('/v2/' + (hub ? '' : prefix + '/') + repo + 'latest',
                                   hub ? '5000' : '5001'), '/checked/' + prefix + '/' + repo + digest);
        assert.equal(requests.at(-1), 'https://${RUNNERS_' + key + '_DOMAIN}/v2/' + repo + 'latest');
    }
});

test('check a fresh grant and exact object on each warm read, then honor revocation', async () => {
    const host = 'https://${RUNNERS_GHCR_DOMAIN}';
    const grant = host + '/token?service=${RUNNERS_GHCR_DOMAIN}&scope=repository:team/image:pull';
    for (const suffix of ['manifests/tag', 'manifests/' + digest, 'blobs/' + digest]) {
        const uri = '/v2/ghcr/team/image/' + suffix;
        const object = host + '/v2/team/image/' + suffix;
        const route = '/checked/ghcr/team/image/' + suffix.replace('/tag', '/' + digest);
        grantStatus = objectStatus = 200;
        requests.length = 0;
        assert.equal(await request(uri), route);
        assert.equal(await request(uri, '5001', 'HEAD'), route);
        grantStatus = 403;
        assert.equal(await request(uri), 403);
        grantStatus = 200;
        objectStatus = 403;
        assert.equal(await request(uri), 403);
        assert.deepEqual(requests, [grant, object, grant, object, grant, grant, object]);
    }
});

test('follow moving tags and fail closed on missing or mismatched digests', async () => {
    const base = '/v2/ghcr/team/image/manifests/';
    const route = '/checked/ghcr/team/image/manifests/';
    assert.equal(await request(base + 'tag'), route + digest);
    manifestDigest = otherDigest;
    assert.equal(await request(base + 'tag'), route + otherDigest);
    assert.equal(await request(base + digest), 502);
    manifestDigest = null;
    assert.equal(await request(base + 'tag'), 502);
    assert.equal(await request(base + digest), 502);
});

test('malformed grants cannot count as private refusals or reach the registry', async () => {
    for (const body of [{}, {token: 42}, {token: ' '}]) {
        grantBody = body;
        requests.length = 0;
        assert.equal(await request('/v2/ghcr/team/image/manifests/tag'), 502);
        assert.equal(requests.length, 1);
    }
});

test('deny writes, supplied credentials and unknown origins before any upstream request', async () => {
    const before = requests.length;
    const uri = '/v2/ghcr/team/image/manifests/tag';
    for (const method of ['PUT', 'DELETE', 'PATCH', 'POST']) {
        assert.equal(await request(uri, '5001', method), 405);
    }
    assert.equal(await request(uri, '5001', 'GET', {Authorization: 'unexpected'}), 403);
    assert.equal(await request('/v2/other/team/image/manifests/tag'), 404);
    assert.equal(requests.length, before);
});

test('distinguish access denial from a missing object, throttling and upstream failure', async () => {
    const uri = '/v2/ghcr/team/image/manifests/tag';
    for (const [status, expected] of [[401, 403], [403, 403], [404, 404], [429, 429], [503, 502]]) {
        grantStatus = status;
        objectStatus = 200;
        assert.equal(await request(uri), expected);
        grantStatus = 200;
        objectStatus = status;
        assert.equal(await request(uri), expected);
    }
});
