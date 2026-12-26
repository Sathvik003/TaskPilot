'use strict';
/**
 * Renders icon.svg to icon.png (1024x1024, transparent corners) with Electron's own renderer.
 * electron-builder turns icon.png into the Windows .ico, the macOS .icns and the Linux icons.
 *
 *   cd frontend && npx electron ../packaging/resources/render-icon.cjs
 */
const fs = require('node:fs');
const path = require('node:path');
const { app, BrowserWindow } = require('electron');

app.disableHardwareAcceleration();
// 512 logical pixels at 2x = 1024 physical pixels (a 1024-high window may not fit the screen).
app.commandLine.appendSwitch('force-device-scale-factor', '2');
app.whenReady().then(async () => {
  const svg = fs.readFileSync(path.join(__dirname, 'icon.svg'), 'utf8');
  const win = new BrowserWindow({
    width: 512,
    height: 512,
    show: false,
    transparent: true,
    frame: false,
    useContentSize: true,
    webPreferences: { offscreen: true, javascript: false, zoomFactor: 1 },
  });
  const html = `<html><body style="margin:0;background:transparent">${svg.replace(/width="1024" height="1024"/, 'width="512" height="512"')}</body></html>`;
  await win.loadURL(`data:text/html;charset=utf-8,${encodeURIComponent(html)}`);
  await new Promise((r) => setTimeout(r, 300));
  const image = await win.webContents.capturePage({ x: 0, y: 0, width: 512, height: 512 });
  const png = image.resize({ width: 1024, height: 1024 }).toPNG();
  fs.writeFileSync(path.join(__dirname, 'icon.png'), png);
  console.log(`icon.png ${image.getSize().width}x${image.getSize().height} -> 1024x1024, ${png.length} bytes`);
  app.quit();
});
