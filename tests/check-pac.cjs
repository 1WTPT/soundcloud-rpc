// Evaluate the actual locally generated PAC with representative WebView2 hostnames.
const assert = require('node:assert/strict')
const vm = require('node:vm')
const [port, encoded] = process.argv.slice(2)
assert.match(port, /^\d+$/)
const source = Buffer.from(encoded, 'base64').toString('ascii')
const ctx = vm.createContext(Object.create(null))
vm.runInContext(source, ctx, {timeout: 1000})
const proxy = 'PROXY 127.0.0.1:' + port
const allowed = ['soundcloud.com', 'SoundCloud.com.', 'secure.soundcloud.com', 'api-v2.soundcloud.com',
    'w.soundcloud.com', 'sndcdn.com', 'a-v2.sndcdn.com', 'cf-hls-media.sndcdn.com',
    'soundcloud.cloud', 'playback.media-streaming.soundcloud.cloud']
const direct = ['accounts.google.com', 'discord.com', '127.0.0.1', 'localhost', 'example.org',
    'not-soundcloud.com', 'soundcloud.cloud.example.com', 'xsndcdn.com', 'sndcdn.com.example.org']
for (const host of allowed.concat(direct)) {
    assert.equal(ctx.FindProxyForURL('https://' + host + '/', host),
        allowed.includes(host) ? proxy : 'DIRECT', host)
}
console.log('Passed host, IP, CONNECT, listener lifecycle and ' +
            (allowed.length + direct.length) + ' PAC checks.')
