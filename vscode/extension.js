'use strict'
const v = require('vscode')
const r = require('./routes')
const key = 'cliExecutable'
const config = () => v.workspace.getConfiguration('chatgpt')
const official = () => v.extensions.getExtension('openai.chatgpt')
const confirm = async (text, detail) =>
  await v.window.showWarningMessage(text, {modal:true, detail}, '继续') === '继续'

exports.activate = context => {
  const state = context.globalState
  const bar = v.window.createStatusBarItem(v.StatusBarAlignment.Right, 12)
  const out = v.window.createOutputChannel('Interrupt MCP')
  const detect = () => r.detect(official()?.extensionPath, state.get('link'))
  const refresh = () => {
    const d = detect()
    const active = config().get(key) === r.name
    bar.text = '$(radio-tower) Interrupt' + (active && !d.launcher ? ' $(warning)' : '')
    bar.tooltip = d.host + ' · ' + (active ? d.launcher || '找不到启动器' : '未使用统一入口')
    bar.show()
  }
  bar.command = 'interruptMcp.menu'
  context.subscriptions.push(out, bar, v.workspace.onDidChangeConfiguration(refresh),
    v.extensions.onDidChange(refresh))
  refresh()
  const show = lines => {
    out.clear()
    out.appendLine(lines.join('\n'))
    out.show(true)
  }
  const done = text => { v.window.showInformationMessage(text) }
  const need = (value, message) => { if (!value) throw Error(message) }
  const reload = async () => {
    if (await v.window.showInformationMessage('已更新设置。请先保存工作，确认当前任务结束后再重载。', '重载窗口') === '重载窗口')
      await v.commands.executeCommand('workbench.action.reloadWindow')
  }
  const preferences = () => v.workspace.getConfiguration('interruptMcp')
  let installing
  async function installLocal(auto) {
    if (installing) return installing
    const {binary, host} = detect()
    const python = preferences().get('pythonPath') || r.locate(process.platform === 'win32' ? 'python' : 'python3')
    need(binary, '当前宿主未找到官方 Codex，请安装后重新检查。')
    need(python && require('node:path').isAbsolute(python), '请在当前宿主指定 interruptMcp.pythonPath。')
    if (!auto && !await confirm('在当前宿主安装并注册 interrupt-local？',
      host + '\n' + python + '\n' + binary + '\n首次安装从 PyPI 下载依赖并写入当前 Codex 配置。')) return
    if (installing) return installing
    installing = v.window.withProgress({location:v.ProgressLocation.Window, title:'Interrupt MCP · 检查 Local 安装'}, async () => {
      const status = await r.installLocal(python, binary)
      if (status === 'installed') done('已注册 interrupt-local。请在当前任务结束后重载 Codex。')
      else if (status === 'ready') { if (!auto) done('interrupt-local 已就绪。') }
      else if (status === 'conflict') throw Error('已有其他或已禁用的 interrupt-local 配置，未覆盖。')
      else throw Error('Local 安装或注册未完成，请检查 ~/.interrupt-mcp/vscode-local。')
      return status
    })
    try { return await installing } finally { installing = undefined }
  }
  function automatic() {
    if (preferences().get('autoInstall') === true)
      installLocal(true).catch(e => v.window.showErrorMessage('Interrupt MCP · ' + e.message))
  }
  context.subscriptions.push(v.workspace.onDidChangeConfiguration(event => {
    if (event.affectsConfiguration('interruptMcp')) automatic()
  }))
  automatic()
  async function action(id) {
    if (id === 'installLocal') return installLocal(false)
    const d = detect()
    const host = d.host + ' · ' + (v.env.remoteName || '本地')
    const current = config().inspect(key)?.globalValue
    if (id === 'inspect') {
      show([host, '官方 Codex    ' + (d.binary || '未找到兼容的内置程序'),
        '启动器          ' + (d.launcher || '未找到'), 'V2 管理程序   ' + (d.cli || '未找到'),
        '当前设置       ' + (config().get(key) || '插件默认值')])
      return d
    }
    if (id === 'remove') {
      need(config().get(key) !== r.name, '请先恢复原来的 Codex 设置。')
      if (await confirm('移除本插件创建的链接？', d.link)) {
        r.removeLink(d.owned)
        await state.update('link', undefined)
        done('已移除原生链接。')
      }
      return
    }
    if (id === 'restore') {
      const backup = state.get('backup')
      need(backup && current === r.name, '本宿主没有备份或设置已被改动，未覆盖。请在原设置宿主恢复。')
      if (await confirm('恢复所有窗口的 Codex CLI 设置？', String(backup.value ?? '默认值'))) {
        need(config().inspect(key)?.globalValue === r.name, '设置已变化。')
        await config().update(key, backup.value, v.ConfigurationTarget.Global)
        await state.update('backup', undefined)
        await reload()
      }
      return
    }
    if (id === 'connect') {
      need(d.binary && d.launcher, '请先准备当前宿主的启动器。')
      if (current === r.name) return done('已设置统一命令名。')
      need(d.cli || (d.managed && d.launcher === d.link && d.owned === d.binary), '无法确认启动器归属，请先准备当前宿主。')
      if (await confirm('将所有窗口的 Codex CLI 改为 interrupt-codex？',
        host + '\n' + d.launcher + '\n此开发设置影响本地及远端。未准备的宿主可能无法启动 Codex。请逐台准备后继续。')) {
        need(config().inspect(key)?.globalValue === current, '设置已变化。')
        await state.update('backup', {value:current, saved:true})
        await config().update(key, r.name, v.ConfigurationTarget.Global)
        await reload()
      }
      return
    }
    if (id === 'prepare') {
      need(d.binary, '请在当前宿主安装官方 Codex 扩展，并检查平台支持。')
      if (d.cli) {
        if (!await confirm('登记此宿主的原生 Codex？', host + '\n' + d.cli + '\n' + d.binary)) return
        await r.run(d.cli, ['vscode-native','--codex', d.binary])
      } else {
        need(!d.launcher || (d.managed && d.launcher === d.link), '已有其他同名程序，未覆盖。')
        if (!await confirm('创建原生链接？此模式不需要 MCP。', host + '\n' + d.link + '\n→ ' + d.binary)) return
        r.installLink(d)
        await state.update('link', d.binary)
      }
      return done('当前宿主已准备。确认所有宿主均已准备后，执行“使用统一命令名”。')
    }
    need(d.cli, '当前宿主需要在同一 PATH 目录安装 V2 的 interrupt 和 interrupt-codex。')
    if (id === 'status') {
      if (!await confirm('读取服务和最近任务？', host + '\n' + d.cli)) return
      const s = await r.run(d.cli, ['status','--json'])
      const lines = [host, 'Session   ' + s.session.state, 'Delivery  ' + s.delivery.state,
        '投递状态   ' + (s.delivery.gate || '未知')]
      if (s.delivery.state === 'ready') {
        for (const kind of ['runs','watches','deliveries']) {
          const {items} = await r.run(d.cli, [kind,'list'])
          lines.push('', kind + ' · ' + items.length, ...items.map(i =>
            [i.run_id || i.watch_id || i.delivery_id || i.id, i.status || i.state].join('  ')))
        }
      }
      return show(lines)
    }
    const enable = id === 'enable'
    if (enable) need(d.binary, '未找到官方 Codex。')
    if (!await confirm(enable ? '注册并启动两个 Full 用户服务？' : '停止接收新任务，排空后停用 Full？',
      host + '\n' + d.cli + '\n请先关闭相关 Codex 客户端。不会迁移旧任务或修改全局设置。')) return
    if (enable) await r.run(d.cli, ['vscode-native','--codex',d.binary])
    await r.run(d.cli, enable ? ['enable','full','--vscode','--codex',d.binary] : ['disable','full','--drain'])
    done(enable ? 'Full 已启动。' : 'Full 已停用，下次启动使用登记的原生程序。')
  }
  let busy = false
  const commands = context.extension.packageJSON.contributes.commands
  for (const {command} of commands) {
    context.subscriptions.push(v.commands.registerCommand(command, async () => {
      if (command === bar.command) {
        const pick = await v.window.showQuickPick(commands.slice(1).map(c => ({label:c.title, id:c.command})),
          {title:'Interrupt MCP · ' + detect().host})
        if (pick) return v.commands.executeCommand(pick.id)
        return
      }
      if (busy) return done('已有操作正在执行。')
      busy = true
      try { return await action(command.split('.')[1]) }
      catch (err) { v.window.showErrorMessage('Interrupt MCP · ' + err.message) }
      finally { busy = false; refresh() }
    }))
  }
}
