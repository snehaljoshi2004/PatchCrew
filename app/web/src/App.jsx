import '@fontsource-variable/bricolage-grotesque'
import '@fontsource-variable/figtree'
import '@fontsource-variable/jetbrains-mono'
import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import Fix from './Fix.jsx'
import Popup from './Popup.jsx'
import Problems from './Problems.jsx'
import Structure from './Structure.jsx'
import './style.css'

const PAGES = { structure: 'Structure', problems: 'Problems', fix: 'Fix' }
const NOT_RUNNING = { kind: 'other', title: 'PatchCrew is not running', message: 'Start it again with "python server.py", then reload this page.' }

async function ask(path, body) {
  let response
  try {
    response = await fetch(`/api/${path}`, body === undefined ? {} : {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-PatchCrew': '1' }, body: JSON.stringify(body),
    })
  } catch {
    throw NOT_RUNNING
  }
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw data.error || NOT_RUNNING
  return data
}

function usePage() {
  const read = () => window.location.hash.slice(1) in PAGES ? window.location.hash.slice(1) : 'home'
  const [page, setPage] = useState(read)
  useEffect(() => {
    const change = () => { setPage(read()); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', change)
    return () => window.removeEventListener('hashchange', change)
  }, [])
  return [page, (name) => { window.location.hash = name === 'home' ? '' : name }]
}

function App() {
  const [page, go] = usePage()
  const [job, setJob] = useState(null)
  const [project, setProject] = useState(null)
  const [fix, setFix] = useState(null)
  const [popup, setPopup] = useState(null)
  const [online, setOnline] = useState(false)
  const [ready, setReady] = useState(false)
  const asked = useRef({ url: '', ids: [] }) // what to repeat after "Try again"

  const load = async () => {
    const state = await ask('state')
    setOnline(state.online)
    setProject(state.project)
    setFix(state.fix)
    setJob(state.job)
    return state
  }
  useEffect(() => { load().catch(setPopup).finally(() => setReady(true)) }, [])

  // While a job runs, ask how far it is
  useEffect(() => {
    if (!job?.running) return
    const timer = setTimeout(async () => {
      try {
        const now = (await ask('job')).job
        if (now?.running) return setJob(now)
        const state = await load()
        finished(now, state)
      } catch (error) {
        setJob(null)
        setPopup(error)
      }
    }, 700)
    return () => clearTimeout(timer)
  }, [job])

  function finished(done, state) {
    if (!done || done.stopped) return
    if (done.error) {
      const again = done.kind === 'open' ? () => open(asked.current.url) : done.kind === 'fix' ? () => patch(asked.current.ids) : pullRequest
      const anyway = done.error.kind === 'not-a-bug' ? () => patch(asked.current.ids, true) : null
      return setPopup({ ...done.error, again, anyway })
    }
    if (done.kind === 'fix') {
      if (!state.fix.fixed) return setPopup({ kind: 'no-fix', title: 'No safe patch was found', failed: state.fix.failed })
      go('fix')
      if (state.fix.warnings.length) setPopup({ kind: 'careful', title: 'Look before you use this patch', list: state.fix.warnings })
    }
  }

  const start = async (path, body) => {
    setPopup(null)
    try {
      const begun = (await ask(path, body)).job
      if (begun.running) setJob(begun)
      else finished(begun, await load()) // some mistakes are found at once
    } catch (error) {
      setPopup(error)
    }
  }
  const open = (url) => { asked.current.url = url; go('home'); start('open', { url }) }
  const patch = (ids, force = false) => { asked.current.ids = ids; start('fix', { ids, force }) }
  const pullRequest = () => start('pull-request', {})
  const throwAway = () => { setPopup(null); setFix(null); go('problems') }

  if (!ready) return null
  const working = job?.running ? job : null
  const shown = project && !(working?.kind === 'open') ? page : 'home'
  const view = shown === 'structure' ? <Structure project={project} />
    : shown === 'problems' ? <Problems project={project} busy={working} onPatch={patch} />
    : shown === 'fix' ? <Fix fix={fix} online={online} project={project} onProblems={() => go('problems')} onPullRequest={pullRequest} onPopup={setPopup} />
    : <Home online={online} project={project} fix={fix} working={working} onOpen={open} />

  return (
    <div className={shown === 'home' ? 'page home' : 'page'}>
      <header>
        <a className="logo" href="#"><Logo />PatchCrew</a>
        {project && shown !== 'home' && (
          <div>
            <nav>{Object.entries(PAGES).map(([name, title]) => (
              <a key={name} href={`#${name}`} className={name} aria-current={shown === name ? 'page' : undefined}>{title}</a>
          ))}</nav>
            <a className="button" href="#">Check another project</a>
          </div>
        )}
      </header>
      <main>
        {working && <Progress job={working} online={online} onStop={() => ask('stop', {}).catch(setPopup)} />}
        {!(working && shown === 'fix') && view}
      </main>
      {popup && <Popup popup={popup} onClose={() => setPopup(null)} onThrowAway={throwAway} />}
    </div>
  )
}

function Home({ online, project, fix, working, onOpen }) {
  const [url, setUrl] = useState('')
  const count = (name) => project.groups.find((g) => g.name === name)?.count ?? 0
  const send = (event) => {
    event.preventDefault()
    if (url.trim()) onOpen(url.trim())
  }
  return (
    <>
      <section className="ask">
        <h1>Find what's broken. Patch it.</h1>
        <p className="lead">Paste any Python project from GitHub. See how it fits together, what's wrong with it, and get a {online ? '' : 'tested '}fix.</p>
        <form onSubmit={send}>
          <input type="text" aria-label="GitHub link" placeholder="github.com/owner/project" value={url} maxLength={500}
            spellCheck="false" autoComplete="off" onChange={(e) => setUrl(e.target.value)} />
          <button className="main" disabled={!!working}>Check it</button>
        </form>
        {online && <p className="muted">This online version works with public projects and never runs their code. For patches that are tested, and for pull requests, <a href="https://github.com/snehaljoshi2004/PatchCrew" target="_blank" rel="noreferrer">use PatchCrew on your own computer</a>.</p>}
      </section>
      {project && !working && (
        <section className="ready">
          <h2>{project.name.split('/')[1]} is ready. Where do you want to start?</h2>
          <div className="cards">
            <a href="#structure" className="card structure">
              <span><strong>Structure</strong>What's where, and where to start</span>
              <svg aria-hidden="true" width="190" height="76" viewBox="0 0 190 76" fill="none"><path d="M36 38h26M62 14v48M62 14h26M62 62h26M124 14h24" stroke="#B7B3CC" strokeWidth="3" strokeDasharray="6 5" /><rect x="2" y="24" width="36" height="28" rx="8" fill="#4A3CB8" /><rect x="86" y="1" width="40" height="26" rx="8" fill="#FFE3A3" /><rect x="86" y="49" width="40" height="26" rx="8" fill="#FFB9A8" /><rect x="146" y="1" width="40" height="26" rx="8" fill="#FFE3A3" /></svg>
            </a>
            <a href="#problems" className="card problems">
              <span><strong>Problems</strong>Sorted from major to minor</span>
              <span className="counts">
                <span className="major"><b>{count('Major')}</b>major</span><span className="medium"><b>{count('Medium')}</b>medium</span><span className="minor"><b>{count('Minor')}</b>minor</span>
              </span>
            </a>
            <a href="#fix" className="card fix">
              <span><strong>Fix</strong>{online ? 'Get the corrected code' : 'Get tested code or a pull request'}</span>
              <span className={fix?.fixed ? 'state done' : 'state'}>{fix?.fixed ? 'Your patch is ready' : 'No patch yet'}</span>
            </a>
          </div>
        </section>
      )}
    </>
  )
}

function Progress({ job, online, onStop }) {
  const [stopping, setStopping] = useState(false)
  const title = { open: 'Checking the project', fix: 'Making a patch', 'pull-request': 'Opening the pull request' }[job.kind]
  const steps = job.steps.slice(-6)
  return (
    <section className="progress" aria-live="polite">
      <div className="top">
        <div><h2>{stopping ? 'Stopping after this step' : title}</h2><p>{online ? 'Large projects can take a few minutes.' : 'The AI runs on your own computer, so this can take a few minutes.'}</p></div>
        {job.kind !== 'pull-request' && <button disabled={stopping} onClick={() => { setStopping(true); onStop() }}>Stop</button>}
      </div>
      <ol>{steps.map((step, i) => (
        <li key={job.steps.length - steps.length + i} className={i === steps.length - 1 ? 'now' : 'done'}><i aria-hidden="true" />{step}</li>
      ))}</ol>
    </section>
  )
}

function Logo() {
  return (
    <svg aria-hidden="true" width="36" height="36" viewBox="0 0 40 40"><rect x="3" y="3" width="34" height="34" rx="9" fill="#3EDCA6" transform="rotate(-8 20 20)" /><rect x="8" y="8" width="24" height="24" rx="5" fill="none" stroke="#1B1445" strokeWidth="2.4" strokeDasharray="5 4" transform="rotate(-8 20 20)" /></svg>
  )
}

createRoot(document.getElementById('root')).render(<App />)
