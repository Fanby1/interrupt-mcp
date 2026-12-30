'use strict'
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { execFile } = require('node:child_process')
const { promisify } = require('node:util')
const exec = promisify(execFile)
const win = process.platform === 'win32'
const suffix = win ? '.exe' : ''
const name = 'interrupt-codex'
const link = path.join(os.homedir(), '.local', 'bin', name)

function executable(file) {
  try {
    fs.accessSync(file, fs.constants.X_OK)
    return fs.statSync(file).isFile()
  } catch { return false }
}

function locate(command, search = process.env.PATH || '') {
  for (const dir of search.split(path.delimiter)) {
    if (!path.isAbsolute(dir)) continue
    const file = path.join(dir, command + suffix)
    if (executable(file)) return file
  }
}

function bundled(root, platform = process.platform, cpu = process.arch) {
  if (!root) return
  const arch = {x64:'x86_64', arm64:'aarch64'}[cpu]
  const system = {darwin:'macos', win32:'windows', linux:'linux'}[platform]
  if (!arch || !system) return
  for (const folder of new Set([system, platform])) {
    const bin = path.join(root, 'bin', folder + '-' + arch, platform === 'win32' ? 'codex.exe' : 'codex')
    if (executable(bin)) return bin
  }
}

function target() {
  try { return fs.readlinkSync(link) } catch { return undefined }
}

function detect(root, owned) {
  const binary = bundled(root)
  const launcher = locate(name)
  const sibling = launcher && path.join(path.dirname(launcher), 'interrupt' + suffix)
  const managed = !!owned && target() === owned
  const scripts = path.join(os.homedir(), '.interrupt-mcp', 'vscode-full', 'venv', win ? 'Scripts' : 'bin')
  const installed = path.join(scripts, 'interrupt' + suffix)
  const localAdapter = path.join(scripts, name + suffix)
  const managedFull = executable(installed) && executable(localAdapter) &&
    fs.existsSync(path.join(scripts, '..', '..', 'installed.json'))
  const linked = managedFull && launcher && fs.realpathSync(launcher) === fs.realpathSync(localAdapter)
  const cli = (linked || (managedFull && !launcher)) ? installed : sibling && executable(sibling) && !(managed && launcher === link) ? sibling : undefined
  return {binary, launcher, cli, managed, managedFull, scripts, owned, link, host: os.hostname()}
}

function installLink(info) {
  if (win || !info.binary) throw Error('需要安装 V2 或受支持的 Unix 版 Codex 扩展。')
  const dir = path.dirname(link)
  if (!(process.env.PATH || '').split(':').includes(dir)) throw Error('请先将 ' + dir + ' 加入扩展宿主 PATH，再重启宿主。')
  fs.mkdirSync(dir, {recursive:true, mode:0o700})
  const stat = fs.statSync(dir)
  if (stat.uid !== process.getuid() || stat.mode & 0o022) throw Error('启动目录必须由当前用户独占写入。')
  if (info.managed && target() === info.owned) {
    if (target() === info.binary) return
    fs.unlinkSync(link)
  }
  fs.symlinkSync(info.binary, link)
}

function removeLink(owned) {
  if (!owned || target() !== owned) throw Error('链接不存在或已被替换，未删除。')
  fs.unlinkSync(link)
}

async function run(cli, args) {
  try {
    const {stdout} = await exec(cli, args, {cwd:os.homedir(), windowsHide:true, maxBuffer: 4194304})
    return JSON.parse(stdout)
  } catch (e) {
    if (e.code === 2 && args[0] === 'disable') {
      let state
      try { state = JSON.parse(e.stdout) } catch {}
      if (state?.disabled === false) throw Error('仍在排空，服务保留。等待任务结束后再试。')
    }
    if (/lock unavailable|installer active/.test(e.stderr || '')) throw Error('启动器或服务正在使用，请先关闭相关客户端后重试。')
    throw Error('执行失败，请在该宿主终端检查 ' + cli + ' ' + args.join(' '))
  }
}

module.exports = {name, detect, installLink, removeLink, run, locate, bundled}

module.exports.install = async function (python, binary, mode) {
  try {
    const result = await exec(python, ['-I', path.join(__dirname, 'install.py'), binary, mode],
      {cwd:os.homedir(), windowsHide:true})
    return result.stdout.trim()
  } catch (e) {
    const detail = e.stderr || ''
    if (detail.includes('BlockingIOError')) throw Error('另一窗口正在安装，请稍后检查。')
    if (detail.includes('tomllib') || detail.includes('venv.EnvBuilder'))
      throw Error('请检查 Python 3.11+、venv 和 Codex 配置。')
    throw Error('安装失败。请检查 Python、PyPI 连接、Codex 配置和用户服务权限。')
  }
}
