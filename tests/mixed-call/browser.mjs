import { chromium } from 'playwright';

const server = await chromium.launchServer({
    host: '0.0.0.0',
    port: 19533,
    executablePath: '/usr/bin/chromium',
    headless: true,
    args: [
        '--disable-background-timer-throttling',
        '--disable-renderer-backgrounding',
        '--disable-backgrounding-occluded-windows',
        '--autoplay-policy=no-user-gesture-required',
        '--use-fake-device-for-media-stream',
        '--use-fake-ui-for-media-stream',
        '--no-proxy-server',
        '--host-resolver-rules=MAP app.call.test 172.28.51.5, MAP room.call.test 172.28.51.5, MAP turn.room.call.test 172.28.51.5, MAP * ~NOTFOUND',
    ],
});
console.log(server.wsEndpoint());
process.on('SIGTERM', async () => await server.close());
