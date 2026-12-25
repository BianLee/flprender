// Reads and presses on-screen controls of one process, for autoexport.py.
// Usage: osascript -l JavaScript fl_driver.js <command> [pid] [args...]
//   trusted [prompt]           may this process control the screen?
//   state <pid>                windows and their controls, as JSON
//   key <pid> <char> [mods]    shortcut, e.g. key 123 r command,shift
//   enter <pid>
//   set <pid> <path> <text>    put text in a field
//   press <pid> <path>         click a control
// A <path> is what `state` reported for a control: window index, then child indexes.

const MAX_DEPTH = 8, MAX_CONTROLS = 400
const CONTROLS = ['AXButton', 'AXCheckBox', 'AXTextField', 'AXRadioButton', 'AXStaticText']
const IDENTIFIED = ['AXButton', 'AXTextField'], VALUED = ['AXCheckBox', 'AXTextField']
// file lists and menus: slow to read, and nothing here needs them
const SKIP = ['AXOutline', 'AXTable', 'AXBrowser', 'AXList', 'AXToolbar', 'AXMenuButton',
  'AXPopUpButton', 'AXTextArea', 'AXScrollBar', 'AXImage', 'AXRuler', 'AXColorWell']

function attempt(f, fallback) {
  try { const v = f(); return v === undefined ? fallback : v } catch (e) { return fallback }
}

function trusted(prompt) {
  ObjC.import('Foundation')
  ObjC.bindFunction('AXIsProcessTrustedWithOptions', ['bool', ['id']])
  const options = $.NSDictionary.dictionaryWithObjectForKey(
    $.NSNumber.numberWithBool(prompt), $('AXTrustedCheckOptionPrompt'))
  return Boolean($.AXIsProcessTrustedWithOptions(options))
}

function processFor(pid) {
  const found = Application('System Events').processes.whose({unixId: Number(pid)})
  if (!found.length) throw new Error('FL Studio is not running')
  return found[0]
}

function plain(v) {
  return ['string', 'number', 'boolean'].includes(typeof v) ? v : null
}

// Every property read is a slow round trip, so ask for all children at once.
// That fails if any one child lacks the property; then ask one by one.
function each(els, count, read) {
  const all = attempt(() => read(els), null)
  if (Array.isArray(all) && all.length === count) return all
  return Array.from({length: count}, (_, i) => attempt(() => read(els[i]), null))
}

function describe(els, path) {
  const roles = attempt(() => els.role(), [])
  const names = each(els, roles.length, e => e.name())
  const labels = each(els, roles.length, e => e.description())
  return roles.map((role, i) => {
    const at = path.concat(i)
    return {
      path: at.join('.'),
      role: role,
      name: String(names[i] || labels[i] || ''),
      id: IDENTIFIED.includes(role) ? String(attempt(() => els[i].attributes.byName('AXIdentifier').value(), '') || '') : '',
      value: VALUED.includes(role) ? plain(attempt(() => els[i].value(), null)) : null,
    }
  })
}

function collect(el, path, out) {
  if (path.length > MAX_DEPTH) return
  for (const child of attempt(() => describe(el.uiElements, path), [])) {
    if (out.length >= MAX_CONTROLS) return
    out.push(child)
    if (!CONTROLS.includes(child.role) && !SKIP.includes(child.role)) {
      const i = Number(child.path.split('.').pop())
      collect(el.uiElements[i], path.concat(i), out)
    }
  }
}

function state(proc) {
  return {
    front: attempt(() => proc.frontmost(), false),
    windows: attempt(() => describe(proc.windows, []), []).map((w, i) => {
      const controls = []
      collect(proc.windows[i], [i], controls)
      return Object.assign(w, {controls: controls})
    }),
  }
}

function resolve(proc, path) {
  const [first, ...rest] = path.split('.').map(Number)
  return rest.reduce((el, i) => el.uiElements[i], proc.windows[first])
}

// Keystrokes go to whichever app is in front, so never send one unless it's FL.
function focus(proc) {
  for (let i = 0; i < 10 && !proc.frontmost(); i++) {
    proc.frontmost = true
    delay(0.2)
  }
  if (!proc.frontmost()) throw new Error("couldn't bring FL Studio to the front")
}

function run(argv) {
  const [command, pid, ...args] = argv
  if (command === 'trusted') return JSON.stringify(trusted(pid === 'prompt'))
  const events = Application('System Events')
  const proc = processFor(pid)
  switch (command) {
    case 'state': return JSON.stringify(state(proc))
    case 'key':
      focus(proc)
      events.keystroke(args[0], {using: (args[1] || '').split(',').filter(Boolean).map(m => m + ' down')})
      break
    case 'enter': focus(proc); events.keyCode(36); break
    case 'set': resolve(proc, args[0]).value = args[1]; break
    case 'press': resolve(proc, args[0]).actions.byName('AXPress').perform(); break
    default: throw new Error('unknown command ' + command)
  }
  return 'true'
}
