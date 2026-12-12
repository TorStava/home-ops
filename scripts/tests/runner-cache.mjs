// Exercise the deployed njs handler with synthetic upstream responses, offline.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';

const source = readFileSync('kubernetes/apps/runner-cache/zot/app/pull.js', 'utf8');
const {default: pull} = await import('data:text/javascript,' + encodeURIComponent(source));
const digest = 'sha256:' + 'a'.repeat(64);
const requests = [];
let allowed = true;

globalThis.ngx = {
    async fetch(url, options) {
        requests.push(url);
        if (url.includes('/token?') || url.includes('/auth?')) {
            assert.equal(options, undefined);
            return Response.json({token: 'anonymous-fixture'});
        }
        assert.equal(options.method, 'HEAD');
        return new Response(null, {
            status: allowed ? 200 : 403,
            headers: {'Docker-Content-Digest': digest},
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

test('recheck even warm tags, digests and blobs after access is revoked', async () => {
    for (const suffix of ['manifests/tag', 'manifests/' + digest, 'blobs/' + digest]) {
        const uri = '/v2/ghcr/team/image/' + suffix;
        allowed = true;
        assert.match(await request(uri), /^\/checked\/ghcr\//);
        allowed = false;
        assert.equal(await request(uri), 403);
        assert.equal(await request(uri, '5001', 'HEAD'), 403);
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
