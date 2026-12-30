// Run with node --test test.js. No user directories or real VS Code settings.
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const Module = require('node:module')

test('prepare, cancel, select, recover and protect foreign links', {skip:process.platform === 'win32'}, async t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(),'vscode-route-'))
  const original = {HOME:process.env.HOME, PATH:process.env.PATH}
  const originalLoad = Module._load
  t.after(() => {
    Module._load = originalLoad
    Object.assign(process.env, original)
    fs.rmSync(root,{force:true,recursive:true})
  })
  process.env.HOME = root
  process.env.PATH = path.join(root,'.local','bin')
  const arch = process.arch === 'arm64' ? 'aarch64' : 'x86_64'
  const binary = path.join(root,'bin',process.platform + '-' + arch,'codex')
  fs.mkdirSync(path.dirname(binary),{recursive:true})
  fs.copyFileSync(process.execPath,binary)
  const commands = {}, state = new Map(), errors = []
  let settings = '/old/cli', consent = false
  const prefs = {}
  const nop = () => {}
  const vscode = {
    env:{}, StatusBarAlignment:{}, ConfigurationTarget:{Global:1},
    window:{
      createStatusBarItem:()=>({show:nop}), createOutputChannel:()=>({}),
      showWarningMessage:async()=>consent?'继续':undefined, showInformationMessage:nop,
      showErrorMessage:message=>errors.push(message)
    },
    workspace:{onDidChangeConfiguration:nop, getConfiguration:section=>section==='interruptMcp'?{get:k=>prefs[k]}:({
      inspect:()=>({globalValue:settings}),get:()=>settings,
      update:async(key,value,scope)=>{ assert.equal(scope,1);settings=value }
    })},
    extensions:{getExtension:()=>({extensionPath:root}), onDidChange:nop},
    commands:{registerCommand:(key,fn)=>{commands[key]=fn}}
  }
  Module._load = function(id,...args) {
    return id === 'vscode' ? vscode : originalLoad.call(this,id,...args)
  }
  require('./extension').activate({subscriptions:[], extension:{packageJSON:require('./package.json')},
    globalState:{get:key=>state.get(key),update:async(key,value)=>state.set(key,value)}})
  const act = id=>commands['interruptMcp.' + id]()
  const link = path.join(process.env.PATH,'interrupt-codex')
  await act('prepare')
  assert(!fs.existsSync(link))
  consent = true
  await act('prepare')
  assert.equal(fs.readlinkSync(link),binary)
  await act('connect')
  assert.equal(settings,'interrupt-codex')
  await act('restore')
  assert.equal(settings,'/old/cli')
  assert.deepEqual(errors,[])
  await act('remove')
  assert(!fs.existsSync(link))
  await act('prepare')
  fs.unlinkSync(link)
  fs.symlinkSync(process.execPath,link)
  await act('remove')
  assert.equal(fs.readlinkSync(link),process.execPath)
  assert.equal(errors.length,1)
  const routes = require('./routes')
  const calls = []
  const modes = []
  prefs.pythonPath = process.execPath
  prefs.autoReload = true
  vscode.ProgressLocation = {Window:10}
  vscode.window.withProgress = (_, fn)=>fn()
  vscode.window.showInformationMessage = (_,choice)=>choice==='取消重载' ? new Promise(()=>{}) : undefined
  vscode.window.state = {focused:true}
  vscode.workspace.textDocuments = []
  vscode.workspace.notebookDocuments = []
  vscode.tasks = {taskExecutions:[]}
  vscode.debug = {}
  vscode.commands.executeCommand = cmd=>calls.push(cmd)
  let status = 'installed'
  t.mock.method(routes,'install',async (_,__,mode)=>{modes.push(mode);return status})
  t.mock.method(global,'setTimeout',fn=>queueMicrotask(fn))
  await act('installLocal')
  status = 'ready'
  await act('installLocal')
  status = 'installed'
  vscode.workspace.textDocuments.push({isDirty:true})
  await act('installLocal')
  prefs.installMode = 'full'
  vscode.workspace.textDocuments.length = 0
  await act('installLocal')
  assert.deepEqual(modes,['local','local','local','full'])
  assert.deepEqual(calls,['workbench.action.reloadWindow'])
  assert.equal(errors.length,1)
})

test('V2 CLI registration and read-only status in an isolated state directory', {
  skip: !process.env.LAB_INTERRUPT
},async t=>{
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'route-v2-'))
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}))
  t.mock.method(require('node:os'),'homedir',()=>dir)
  const {run} = require('./routes')
  const prefix = ['--home',dir]
  const native = await run(process.env.LAB_INTERRUPT,[...prefix,'vscode-native','--codex',process.execPath])
  assert.equal(native.codex,fs.realpathSync(process.execPath))
  const status = await run(process.env.LAB_INTERRUPT,[...prefix,'status','--json'])
  assert.equal(status.session.state,'unavailable')
  assert.equal(status.delivery.state,'unavailable')
})

test('existing disabled Local entry is preserved', {skip: !process.env.LAB_CODEX},async t=>{
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'mcp-config-'))
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}))
  const config = path.join(dir,'config.toml')
  const original = '[mcp_servers.interrupt-local]\nenabled = false\ncommand = "/original"\n'
  fs.writeFileSync(config, original)
  const output = require('node:child_process').execFileSync(process.env.LAB_PYTHON || 'python3',
    ['-I',path.join(__dirname,'install.py'),process.env.LAB_CODEX],
    {cwd:dir,env:{...process.env,HOME:dir,CODEX_HOME:dir},encoding:'utf8'})
  assert.equal(output.trim(),'conflict')
  assert.equal(fs.readFileSync(config,'utf8'),original)
  assert(!fs.existsSync(path.join(dir,'.interrupt-mcp/vscode-local/venv')))
})

test('official extension platform directories', t => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(),'codex-layout-'))
  t.after(()=>fs.rmSync(root,{force:true,recursive:true}))
  const {bundled} = require('./routes')
  for (const [system,arch,dir,file] of [
    ['win32','x64','windows-x86_64','codex.exe'],
    ['darwin','arm64','macos-aarch64','codex'],
    ['linux','x64','linux-x86_64','codex']
  ]) {
    const bin = path.join(root,'bin',dir,file)
    fs.mkdirSync(path.dirname(bin),{recursive:true})
    fs.writeFileSync(bin,'fixture',{mode:0o700})
    assert.equal(bundled(root,system,arch),bin)
  }
})
