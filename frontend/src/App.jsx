import { adminUrl } from './services/adminUrl'
import { useState, useEffect } from 'react'
import { readAnalysisSession, saveAnalysisSession, clearAnalysisSession } from './services/analysisSession'
import { credentialStore } from './services/credentialStore'
import PipelineDashboard from './components/dashboard/PipelineDashboard'
import ThemeToggle from './components/dashboard/ThemeToggle'
import LandingPage from './components/landing/LandingPage'
import AdminDashboard from './pages/admin/AdminDashboard'
import SampleRun from './pages/SampleRun'
import { ArrowLeft } from 'lucide-react'

function App() {
  const adminDestination = adminUrl();
  const redirectAdmin = window.location.pathname.startsWith('/admin') &&
    new URL(adminDestination, window.location.href).origin !== window.location.origin;
  const [savedAnalysis] = useState(() => window.location.pathname.startsWith('/admin') ? null : readAnalysisSession())
  const [repoUrlInput, setRepoUrlInput] = useState(savedAnalysis?.repoUrl || '')
  const [activeTaskId, setActiveTaskId] = useState(savedAnalysis?.taskId || null)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [errorMsg, setErrorMsg] = useState(null)
  const [batchTasks, setBatchTasks] = useState(savedAnalysis?.tasks || [])
  const [isPipelineRunning, setIsPipelineRunning] = useState(!!savedAnalysis?.taskId)


  useEffect(() => {
    if (localStorage.getItem('theme') === 'dark' || (!('theme' in localStorage) && window.matchMedia('(prefers-color-scheme: dark)').matches)) {
      document.documentElement.classList.add('dark')
    } else {
      document.documentElement.classList.remove('dark')
    }
  }, [])


  useEffect(() => {
    if (activeTaskId) saveAnalysisSession(activeTaskId, repoUrlInput, batchTasks)
  }, [activeTaskId, repoUrlInput, batchTasks])

  useEffect(() => {
    if (redirectAdmin) window.location.replace(adminDestination)
  }, [redirectAdmin, adminDestination])

  if (window.location.pathname.startsWith('/admin')) {
    if (redirectAdmin) return <a href={adminDestination}>Open admin dashboard</a>
    return <AdminDashboard />
  }

  if (new URLSearchParams(window.location.search).get('sample') === '1') return <SampleRun />

  const startAnalysis = async (e) => {
    if (e) e.preventDefault()
    if (isSubmitting) return
    const repoUrl = repoUrlInput.trim().replace(/\/$/, '')
    if (!/^https:\/\/github\.com\/[a-zA-Z0-9_.-]+\/(?:[a-zA-Z0-9_.-]+|\*)$/.test(repoUrl)) {
      setErrorMsg('Enter a public GitHub repository URL (https://github.com/owner/repository) or organization wildcard (https://github.com/owner/*).')
      return
    }
    setRepoUrlInput(repoUrl)
    
    setErrorMsg(null)
    setIsSubmitting(true)
    setIsPipelineRunning(true)
    
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 15000); // 15s timeout
    
    try {
      const apiUrl = import.meta.env.VITE_API_URL || '';
      const res = await fetch(`${apiUrl}/api/v1/analyze`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ repo_url: repoUrl }),
        signal: controller.signal
      })
      
      clearTimeout(timeoutId);
      
      if (!res.ok) {
        if (res.status === 429) {
          throw new Error("Too many analysis requests. Please wait before starting another analysis.");
        }
        
        let errMsg = `Server returned ${res.status}`;
        try {
          const errData = await res.json();
          if (errData.detail) errMsg = errData.detail;
        } catch {
          // ignore parsing error
        }
        throw new Error(errMsg);
      }
      
      const data = await res.json()
      if (!data.task_id && !data.tasks?.length) {
        throw new Error('The server did not create an analysis task. Please try again.')
      }
      
      if (data.tasks && data.tasks.length > 0) {
        setBatchTasks(data.tasks)
        data.tasks.forEach(t => {
          if (t.view_token) credentialStore.setViewToken(t.task_id, t.view_token);
        });
        setActiveTaskId(data.tasks[0].task_id)
      } else {
        setBatchTasks([])
        if (data.view_token && data.task_id) credentialStore.setViewToken(data.task_id, data.view_token);
        setActiveTaskId(data.task_id || null)
      }
    } catch (error) {
      console.error(error)
      if (error.name === 'AbortError') {
        setErrorMsg('Connection timed out. Could not connect to the backend.')
      } else {
        setErrorMsg(error.message || 'Failed to start analysis. Is the backend running?')
      }
      setIsPipelineRunning(false)
    } finally {
      setIsSubmitting(false)
      clearTimeout(timeoutId);
    }
  }


  if (!activeTaskId && batchTasks.length === 0 && !isPipelineRunning) {
    return (
      <LandingPage 
        repoUrlInput={repoUrlInput} 
        setRepoUrlInput={setRepoUrlInput} 
        startAnalysis={startAnalysis} 
        isSubmitting={isSubmitting} 
        errorMsg={errorMsg}
      />
    )
  }


  return (
    <div className="container mx-auto px-4 pt-6 pb-4 relative z-10 min-h-[100dvh] flex flex-col selection:bg-primary/30">
      
      <div className="flex items-center justify-between mb-8">
        <button 
          onClick={() => {
            clearAnalysisSession()
            setActiveTaskId(null)
            setBatchTasks([])
            setIsPipelineRunning(false)
          }}
          className="flex items-center gap-2 text-sm font-medium text-muted-foreground hover:text-foreground transition-colors"
        >
          <ArrowLeft className="w-4 h-4" />
          Back to Home
        </button>

        <div className="flex items-center gap-4">
          <ThemeToggle />
          <a 
            href={adminUrl()}
            className="hidden sm:flex items-center gap-2 bg-card border border-border hover:border-primary text-foreground hover:bg-accent px-4 py-2 rounded-full font-medium transition-all text-sm shadow-sm"
          >
            Admin Dashboard
          </a>
        </div>
      </div>

      <header className="mb-10 animate-fade-in-down flex items-center gap-6">
        <img src="/logo.jpg" alt="CodeSentinel Logo" className="w-16 h-16 rounded-full shadow-lg object-cover shrink-0 border border-border" />
        <div className="flex flex-col min-w-0 flex-1">
          <h1 className="text-3xl font-bold text-foreground tracking-tight">
            Analysis Workspace
          </h1>
          <p className="text-sm text-muted-foreground font-mono break-all">
            {repoUrlInput || 'Restored analysis'}
          </p>
        </div>
      </header>

      <main className="flex-1">
        {errorMsg && (
          <div className="mb-6 p-4 bg-destructive/10 text-destructive-foreground rounded-xl border border-destructive/20 font-medium">
            {errorMsg}
          </div>
        )}

        {batchTasks.length > 1 && (
          <div className="flex gap-2 mb-6 overflow-x-auto pb-2 scrollbar-thin scrollbar-thumb-border">
            {batchTasks.map(task => (
              <button
                key={task.task_id}
                onClick={() => setActiveTaskId(task.task_id)}
                className={`px-4 py-2 rounded-full whitespace-nowrap text-sm font-medium transition-all ${activeTaskId === task.task_id ? 'bg-primary text-primary-foreground shadow-md border border-primary' : 'bg-card text-muted-foreground border border-border hover:border-primary/50'}`}
              >
                {task.repo_url.split('/').pop()}
              </button>
            ))}
          </div>
        )}

        {isPipelineRunning && !activeTaskId && batchTasks.length === 0 && !errorMsg ? (
          <div className="flex flex-col items-center justify-center p-12 bg-card border border-border rounded-xl shadow-sm text-center min-h-[400px]">
            <div className="w-12 h-12 border-4 border-primary border-t-transparent rounded-full animate-spin mb-6"></div>
            <h2 className="text-xl font-bold text-foreground mb-2">Creating analysis task</h2>
            <p className="text-muted-foreground">Connecting to analysis worker...</p>
          </div>
        ) : batchTasks.length > 0 ? (
          batchTasks.map(task => (
            <PipelineDashboard 
              key={task.task_id} 
              taskId={task.task_id} 
              hidden={activeTaskId !== task.task_id}
              onComplete={() => setIsPipelineRunning(false)}
            />
          ))
        ) : activeTaskId ? (
          <PipelineDashboard 
            taskId={activeTaskId} 
            hidden={false} 
            onComplete={() => setIsPipelineRunning(false)}
          />
        ) : null}
      </main>
      
      <footer className="mt-auto pt-12 pb-4 text-center border-t border-border opacity-50">
        <p className="text-xs font-medium tracking-wider text-muted-foreground uppercase">
          &copy; {new Date().getFullYear()} CodeSentinel
        </p>
      </footer>
    </div>
  )
}

export default App
