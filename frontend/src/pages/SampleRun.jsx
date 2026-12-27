import { useState } from 'react'
import { sampleRun as run } from '../data/sampleRun'

const steps = ['Repository', 'Findings', 'Approval', 'Diff', 'Pull request']

export default function SampleRun() {
  // The optional fragment makes individual replay steps linkable; it does
  // not refer to a live job or cause any network or approval operation.
  const initial = steps.findIndex((step) => '#' + step.toLowerCase().replace(' ', '-') === window.location.hash)
  const [step, setStep] = useState(Math.max(0, initial))
  const [approved, setApproved] = useState(false)

  return (
    <main className="min-h-screen bg-[#121212] text-[#FAFAFA] px-5 py-10">
      <div className="max-w-4xl mx-auto space-y-6">
        <a href="/" className="text-sm text-[#C4B5FD]">← Back to home</a>
        <header>
          <p className="text-sm text-[#C4B5FD] font-medium">Saved benchmark demo · no API requests</p>
          <h1 className="text-3xl font-bold mt-2">Explore a CodeSentinel run</h1>
          <p className="mt-2 text-[#A1A1AA]">Historical results and diff from benchmark PR #25. The approval interaction is illustrative, not a recorded approval or a live job.</p>
        </header>
        <nav aria-label="Sample steps" className="flex flex-wrap gap-2">
          {steps.map((label, index) => (
            <button key={label} type="button" aria-current={step === index ? 'step' : undefined} onClick={() => setStep(index)}
              className={`rounded-lg px-4 py-2 border text-sm ${step === index ? 'bg-[#6D28D9] border-[#A78BFA]' : 'border-[#414141] bg-[#222]'}`}>{label}</button>
          ))}
        </nav>
        <section className="bg-[#202020] border border-[#414141] rounded-xl p-6 sm:p-8 min-h-[320px]" aria-live="polite">
          {step === 0 && <>
            <h2 className="text-xl font-semibold">Repository URL</h2>
            <p className="break-all font-mono text-sm bg-[#111] border border-[#414141] p-4 rounded-lg my-6">{run.repo}</p>
            <p className="text-[#A1A1AA]">Open an archived polyglot benchmark result without submitting a repository or consuming LLM quota.</p>
          </>}
          {step === 1 && <>
            <h2 className="text-xl font-semibold">Investigated findings</h2>
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 my-5">
              {[[run.findings, 'Detected'], [run.investigated, 'Investigated'], [run.attempts, 'Patch attempts'], [run.scanCleared, 'Scan cleared'], [run.testsPassed, 'Tests passed'], [run.review, 'Needs review']].map(([value, label]) =>
                <div key={label} className="bg-[#161616] p-3 rounded-md"><p className="text-2xl font-bold">{value}</p><p className="text-xs text-[#A1A1AA]">{label}</p></div>)}
            </div>
            <p className="text-sm text-[#A1A1AA] mb-2">Representative findings (excerpt, not the full 51 findings)</p>
            {run.excerpt.map(([file, issue, status]) => <div key={issue} className="border-t border-[#414141] py-3 flex flex-wrap justify-between gap-2 text-sm"><div><p>{issue}</p><p className="font-mono text-xs text-[#A1A1AA]">{file}</p></div><span className={status === 'Scan cleared' || status === 'Tests passed' ? 'text-green-400' : 'text-amber-400'}>{status}</span></div>)}
          </>}
          {step === 2 && <>
            <p className="text-amber-400 text-sm">Illustrative approval gate</p>
            <h2 className="text-xl font-semibold mt-2">Review a high-risk authorization repair</h2>
            <p className="my-4 text-[#A1A1AA]">The proposed role check changes who can edit reports. An actual live run requires a scoped approval credential; this replay does not send any decision.</p>
            <button type="button" onClick={() => { setApproved(true); setStep(3) }} className="bg-[#6D28D9] px-5 py-3 rounded-lg font-medium">Approve in demo only</button>
          </>}
          {step === 3 && <>
            <h2 className="text-xl font-semibold">Generated diff (excerpt)</h2>
            {approved && <p className="text-sm text-[#C4B5FD] mt-2">Illustrative approval accepted locally.</p>}
            <p className="font-mono text-sm text-[#A1A1AA] my-4">labcore/orders.py · actual PR #25 diff</p>
            <pre className="bg-[#111] rounded-lg p-4 overflow-x-auto text-sm">{run.patch.map((line, index) => <span key={index} className={'block ' + (line.startsWith('+') ? 'text-green-400' : line.startsWith('-') ? 'text-red-400' : 'text-[#FAFAFA]')}>{line}</span>)}</pre>
            <p className="text-sm text-[#A1A1AA] mt-5">{run.applied} of {run.attempts} patch attempts applied; application does not establish independent verification.</p>
          </>}
          {step === 4 && <>
            <h2 className="text-xl font-semibold text-amber-400">Completed with review required</h2>
            <p className="my-4">All five test suites passed: {run.suites.join(', ')}.</p>
            <p className="text-[#A1A1AA] mb-6">Five findings still required review, including password security, batch fallbacks and a deferred cycle. The system created a draft PR rather than asserting complete verification.</p>
            <a href={run.pullRequest} target="_blank" rel="noreferrer" className="inline-block bg-[#6D28D9] rounded-lg px-5 py-3 font-medium">View actual GitHub PR #25</a>
          </>}
        </section>
        <div className="flex justify-between gap-2">
          <button type="button" disabled={step === 0} onClick={() => setStep(step - 1)} className="border border-[#414141] rounded-lg px-5 py-2 disabled:opacity-40">Previous</button>
          <button type="button" disabled={step === steps.length - 1} onClick={() => setStep(step + 1)} className="bg-[#6D28D9] rounded-lg px-5 py-2 disabled:opacity-40">Next</button>
        </div>
      </div>
    </main>
  )
}
