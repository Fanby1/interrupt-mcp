// Only run in disposable hosted runners, never use a developer's VS Code profile.
const {runTests, runVSCodeCommand, downloadAndUnzipVSCode} = require('@vscode/test-electron')
const fs = require('node:fs')
const path = require('node:path')

async function main() {
  if (process.env.GITHUB_ACTIONS !== 'true') throw Error('Hosted CI only')
  const root = fs.mkdtempSync(path.join(process.env.RUNNER_TEMP,'interrupt-gui-'))
  const data = path.join(root,'data')
  const args = ['--user-data-dir',data,'--extensions-dir',path.join(root,'extensions')]
  const options = {version:'stable'}
  let vscodeExecutablePath = await downloadAndUnzipVSCode(options)
  if (process.platform === 'darwin' && !fs.existsSync(vscodeExecutablePath)) {
    const dir = path.dirname(vscodeExecutablePath)
    const executable = require('node:child_process').execFileSync('/usr/libexec/PlistBuddy',
      ['-c','Print :CFBundleExecutable',path.join(dir,'..','Info.plist')],{encoding:'utf8'}).trim()
    vscodeExecutablePath = path.join(dir,executable)
  }
  process.env.CODEX_HOME = path.join(root,'codex')
  fs.mkdirSync(process.env.CODEX_HOME)
  fs.mkdirSync(path.join(data,'User'),{recursive:true})
  fs.writeFileSync(path.join(data,'User','settings.json'),JSON.stringify({
    'interruptMcp.autoInstall':true,'interruptMcp.autoReload':false,
    'interruptMcp.pythonPath':process.env.LAB_PYTHON,
    'extensions.autoUpdate':false,'telemetry.telemetryLevel':'off','chatgpt.openOnStartup':false
  }))
  for (const id of ['openai.chatgpt',path.resolve(process.argv[2])]) {
    const result = await runVSCodeCommand([...args,'--install-extension',id,'--force'],options)
    console.log(result.stdout)
  }
  await runTests({vscodeExecutablePath,extensionDevelopmentPath:__dirname,
    extensionTestsPath:path.join(__dirname,'test.js'),launchArgs:[...args,'--disable-gpu']})
}
main().catch(e=>{ console.error(e.message, e.stderr || '', e.stdout || ''); process.exitCode=1 })
