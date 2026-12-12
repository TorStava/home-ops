// Never forward client credentials, follow client-supplied URLs or cache a grant.
const docker = '${RUNNERS_CACHE_DOCKER_DOMAIN}';
const ghcr = '${RUNNERS_GHCR_DOMAIN}';
const quay = '${RUNNERS_QUAY_DOMAIN}';
const mcr = '${RUNNERS_MCR_DOMAIN}';

function origin(prefix) {
    switch (prefix) {
    case 'docker':
        return [docker, 'https://${RUNNERS_CACHE_AUTH_DOMAIN}/token?service=registry.${RUNNERS_DOCKER_DOMAIN}'];
    case 'ghcr':
        return [ghcr, 'https://' + ghcr + '/token?service=' + ghcr];
    case 'quay':
        return [quay, 'https://' + quay + '/v2/auth?service=' + quay];
    case 'mcr':
        return [mcr, null];
    }
}

// A refusal probe must never pass because of a rate limit or broken upstream.
function upstreamError(status) {
    if (status === 401 || status === 403) return 403;
    if (status === 404 || status === 429) return status;
    return 502;
}

async function handle(r) {
    if (r.method !== 'GET' && r.method !== 'HEAD') return r.return(405);
    if (r.headersIn.Authorization) return r.return(403);
    if (r.uri === '/v2/') return r.return(200, '{}');

    // Parse the raw path once. Drop Docker's mirror query string.
    const path = r.variables.request_uri.split('?')[0];
    if (path !== r.uri || !path.startsWith('/v2/')) return r.return(404);
    const parts = path.slice(4).split('/');
    const prefix = r.variables.server_port === '5000' ? 'docker' : parts.shift();
    const upstream = origin(prefix);
    const ref = parts.pop();
    const kind = parts.pop();
    const repo = parts.join('/');
    const digest = /^sha256:[a-f0-9]{64}$/;
    if (!upstream || !repo || repo.length > 255 ||
        !parts.every(p => /^[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*$/.test(p))) return r.return(404);
    if (kind !== 'manifests' && kind !== 'blobs') return r.return(404);
    if (!digest.test(ref) && (kind !== 'manifests' || !/^[\w][\w.-]{0,127}$/.test(ref))) return r.return(404);

    try {
        const headers = {Accept: 'application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json, */*'};
        if (upstream[1]) {
            const grant = await ngx.fetch(upstream[1] + '&scope=repository:' + repo + ':pull');
            if (grant.status !== 200) return r.return(upstreamError(grant.status));
            const body = await grant.json();
            const token = body.token || body.access_token;
            if (typeof token !== 'string' || !/^\S+$/.test(token)) return r.return(502);
            headers.Authorization = 'Bearer ' + token;
        }

        const base = repo + '/' + kind + '/';
        const check = await ngx.fetch('https://' + upstream[0] + '/v2/' + base + ref,
                                      {method: 'HEAD', headers});
        // Registries can authorize a blob by redirecting to a signed CDN URL.
        const redirect = kind === 'blobs' && [302, 307].includes(check.status) &&
                         /^https:\/\//.test(check.headers.get('Location'));
        if (check.status !== 200 && !redirect) return r.return(upstreamError(check.status));

        // Pin tags to the exact public manifest. Never fall back to an old tag.
        const id = kind === 'blobs' ? ref : check.headers.get('Docker-Content-Digest');
        if (!digest.test(id) || (digest.test(ref) && id !== ref)) return r.return(502);
        r.internalRedirect('/checked/' + prefix + '/' + base + id);
    } catch (e) {
        r.return(502);
    }
}

export default {handle};
