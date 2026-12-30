const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const v = require('vscode')

exports.run = async function () {
  const codex = v.extensions.getExtension('openai.chatgpt')
  const extension = v.extensions.getExtension('Fanby1.interrupt-mcp')
  assert(codex && extension, 'Both extensions must be installed')
  console.log('VS Code', v.version, 'Codex', codex.packageJSON.version, process.platform, process.arch)
  await extension.activate()
  const env = await v.commands.executeCommand('interruptMcp.inspect')
  assert(env.binary && fs.existsSync(env.binary), 'Missing bundled Codex in ' + codex.extensionPath)
  assert.equal(v.workspace.getConfiguration('interruptMcp').get('autoInstall'), true)
  const file = path.join(process.env.CODEX_HOME,'config.toml')
  for (let i=0;i<300;i++) {
    if (fs.existsSync(file) && fs.readFileSync(file,'utf8').includes('[mcp_servers.interrupt-local]')) {
      await codex.activate()
      assert.equal(codex.isActive, true)
      console.log('PASS: real extension host, automatic Local registration, Codex activated')
      return
    }
    await new Promise(resolve => setTimeout(resolve,1000))
  }
  throw Error('Local registration timed out')
}
