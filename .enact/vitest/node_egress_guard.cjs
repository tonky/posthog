'use strict';
// Loopback-only egress guard for PostHog E2E Node runtimes (Board 358).
// Loaded via NODE_OPTIONS=--require on Playwright (covering APIRequestContext,
// redirects, and Node fetch) and Node services (ingestion-*, cdp-api).
// Keeps installation, GeoIP, and tiktoken setup outside this guard.

const dns = require('node:dns');
const Module = require('node:module');
const net = require('node:net');

if (!globalThis.__enactNodeEgressGuardInstalled) {
    globalThis.__enactNodeEgressGuardInstalled = true;
    const loggedHosts = new Set();

    const stripBrackets = (host) => {
        if (typeof host !== 'string') return '';
        const trimmed = host.trim().toLowerCase();
        if (trimmed.startsWith('[') && trimmed.endsWith(']')) {
            return trimmed.slice(1, -1);
        }
        return trimmed;
    };

    const isLoopbackIpv4 = (addr) => {
        const parts = addr.split('.');
        if (parts.length !== 4) return false;
        const nums = parts.map((p) => (/^\d+$/.test(p) ? Number(p) : -1));
        if (nums.some((n) => n < 0 || n > 255)) return false;
        return nums[0] === 127;
    };

    const isLoopbackHost = (rawHost) => {
        if (rawHost === undefined || rawHost === null || rawHost === '') return true;
        const host = stripBrackets(String(rawHost));
        if (!host) return true;
        if (host === 'localhost' || host === 'localhost.' || host === '::1') return true;
        if (net.isIPv4(host)) return isLoopbackIpv4(host);
        if (net.isIPv6(host)) {
            if (host === '0:0:0:0:0:0:0:1') return true;
            if (host.startsWith('::ffff:')) {
                const v4 = host.slice('::ffff:'.length);
                return net.isIPv4(v4) && isLoopbackIpv4(v4);
            }
            return false;
        }
        return false;
    };

    const makeBlockedError = (kind, host) => {
        const err = new Error(`Blocked non-loopback ${kind} target: ${host}`);
        err.code = 'ECONNREFUSED';
        err.errno = -111;
        err.syscall = kind;
        err.hostname = host;
        if (!loggedHosts.has(host)) {
            loggedHosts.add(host);
            process.stderr.write(`[node-egress-guard] blocked non-loopback ${kind}: ${host}\n`);
        }
        return err;
    };

    const extractConnectHost = (args) => {
        let first = args[0];
        let second = args[1];
        // Node's internal normalized signature: [options, callback]
        if (Array.isArray(first)) {
            first = first[0];
            second = first && typeof first === 'object' ? undefined : args[0][1];
        }
        if (first && typeof first === 'object') {
            if (typeof first.path === 'string' && first.path.length > 0 && first.port === undefined && !first.host) {
                return null; // IPC / Unix domain socket
            }
            if (typeof first.host === 'string') return first.host;
            if (typeof first.hostname === 'string') return first.hostname;
            return 'localhost';
        }
        if (typeof first === 'string') {
            // Unix socket path unless numeric port string
            if (!/^\d+$/.test(first)) return null;
            return typeof second === 'string' ? second : 'localhost';
        }
        if (typeof first === 'number') {
            return typeof second === 'string' ? second : 'localhost';
        }
        return 'localhost';
    };

    const origConnect = net.Socket.prototype.connect;
    net.Socket.prototype.connect = function (...args) {
        const host = extractConnectHost(args);
        if (host !== null && !isLoopbackHost(host)) {
            const err = makeBlockedError('connect', stripBrackets(host));
            process.nextTick(() => {
                this.destroy(err);
            });
            return this;
        }
        return origConnect.apply(this, args);
    };

    const origLookup = dns.lookup;
    dns.lookup = function (hostname, options, callback) {
        const cb = typeof options === 'function' ? options : callback;
        if (typeof hostname === 'string' && !isLoopbackHost(hostname)) {
            const err = makeBlockedError('dns', stripBrackets(hostname));
            if (typeof cb === 'function') {
                process.nextTick(() => cb(err));
                return {};
            }
            throw err;
        }
        return origLookup.apply(this, arguments);
    };

    if (dns.promises && typeof dns.promises.lookup === 'function') {
        const origPromisesLookup = dns.promises.lookup.bind(dns.promises);
        dns.promises.lookup = async function (hostname, options) {
            if (typeof hostname === 'string' && !isLoopbackHost(hostname)) {
                throw makeBlockedError('dns', stripBrackets(hostname));
            }
            return origPromisesLookup(hostname, options);
        };
    }

    const wrapResolveSync = (target, name, isPromise) => {
        if (!target || typeof target[name] !== 'function') return;
        const orig = target[name];
        target[name] = function (hostname, ...rest) {
            if (typeof hostname === 'string' && !isLoopbackHost(hostname)) {
                const err = makeBlockedError('dns', stripBrackets(hostname));
                if (isPromise) return Promise.reject(err);
                const cb = rest[rest.length - 1];
                if (typeof cb === 'function') {
                    process.nextTick(() => cb(err));
                    return {};
                }
                throw err;
            }
            return orig.call(this, hostname, ...rest);
        };
    };

    const resolveMethods = [
        'resolve', 'resolve4', 'resolve6', 'resolveAny', 'resolveCaa', 'resolveCname',
        'resolveMx', 'resolveNaptr', 'resolveNs', 'resolvePtr', 'resolveSoa', 'resolveSrv', 'resolveTxt',
    ];
    for (const method of resolveMethods) {
        wrapResolveSync(dns, method, false);
        wrapResolveSync(dns.promises, method, true);
        if (dns.Resolver && dns.Resolver.prototype) {
            wrapResolveSync(dns.Resolver.prototype, method, false);
        }
        if (dns.promises && dns.promises.Resolver && dns.promises.Resolver.prototype) {
            wrapResolveSync(dns.promises.Resolver.prototype, method, true);
        }
    }

    if (typeof Module.syncBuiltinESMExports === 'function') {
        Module.syncBuiltinESMExports();
    }
}
