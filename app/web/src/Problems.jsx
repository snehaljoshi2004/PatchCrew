import { useState } from 'react'

const MEANING = { Major: 'Crashes or is unsafe', Medium: 'Can cause trouble', Minor: 'Untidy, but harmless', 'Reported on GitHub': 'Written by people who use it' }
const SHOWN = 8

export default function Problems({ project, busy, onPatch }) {
  const { groups, issue } = project
  const possible = new Set(groups.flatMap((g) => g.items).filter((p) => p.id && !p.whyNot).map((p) => p.id))
  // The most serious problem is chosen already, because that is where most people start
  const [chosen, setChosen] = useState(() => new Set([...possible].filter((id) => issue ? id === `g${issue.number}` : id === 'p0' && groups[0].count)))
  const toggle = (id) => setChosen((old) => {
    const next = new Set(old)
    if (!next.delete(id)) next.add(id)
    return next
  })
  const major = groups[0].count
  const total = groups.reduce((sum, g) => sum + g.count, 0)
  const title = issue ? `Issue #${issue.number}: ${issue.title}`
    : major ? `${major} major problem${major > 1 ? 's' : ''} to fix first`
    : total ? 'No major problems' : 'No problems found'

  return (
    <>
      <div>
        <h1>{title}</h1>
        {issue && <p className="lead">{issue.analysis}</p>}
        {!total && <p className="lead">These checks found nothing. That does not prove the code has no bugs.</p>}
      </div>
      <div className="groups">{groups.filter((g) => g.count).map((group) => (
        <Group key={group.name} group={group} chosen={chosen} onToggle={toggle} />
      ))}</div>
      {possible.size > 0 && (
        <div className="bar">
          <strong>{chosen.size === 0 ? 'Choose a problem to patch' : `${chosen.size} problem${chosen.size > 1 ? 's' : ''} chosen`}</strong>
          <button className="main" disabled={!chosen.size || !!busy} onClick={() => onPatch([...chosen])}>Patch it</button>
        </div>
      )}
    </>
  )
}

function Group({ group, chosen, onToggle }) {
  const [all, setAll] = useState(false)
  const items = all ? group.items : group.items.slice(0, SHOWN)
  return (
    <section className={`group ${group.name.split(' ')[0].toLowerCase()}`}>
      <div className="head"><b>{group.count}</b><div><h2>{group.name}</h2>{MEANING[group.name]}</div></div>
      {items.map((p, i) => (
        <article key={p.id || i}>
          <h3>{p.title}</h3>
          {p.file && <code>{p.file}{p.lines.length > 0 && `, line${p.lines.length > 1 ? 's' : ''} ${p.lines.join(', ')}`}</code>}
          {p.detail && <p>{p.detail}</p>}
          {p.whyNot ? <p className="why">{p.whyNot}</p>
            : <button aria-pressed={chosen.has(p.id)} onClick={() => onToggle(p.id)}>{chosen.has(p.id) ? 'Chosen' : 'Choose'}</button>}
        </article>
      ))}
      {group.items.length > items.length && <button onClick={() => setAll(true)}>Show {group.items.length - items.length} more</button>}
    </section>
  )
}
