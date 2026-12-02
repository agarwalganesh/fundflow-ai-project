import React, { useEffect } from 'react'
import { BrowserRouter, Routes, Route } from 'react-router-dom'
import Layout from './layouts/Layout'
import Landing from './pages/Landing'
import Dashboard from './pages/Dashboard'
import ResumeUpload from './pages/ResumeUpload'
import CompanyDetails from './pages/CompanyDetails'
import Companies from './pages/Companies'
import { ensureSessionToken } from './services/api'

/**
 * Best-effort mint of a production session bearer token on app
 * bootstrap.
 *
 * Fires once when the React tree mounts. Calls the backend's
 * ``POST /api/auth/session`` endpoint, which mints a JWT whose
 * ``sub`` is a server-generated opaque user id and persists it in
 * localStorage. After this resolves, every subsequent API call
 * carries an ``Authorization: Bearer <token>`` header.
 *
 * If the network request fails the bootstrap component silently
 * resolves and the next user-visible API call surfaces the
 * failure to the UI (the response interceptor has already cleared
 * any bad token).
 */
function Bootstrap() {
  useEffect(() => {
    ensureSessionToken()
  }, [])
  return null
}

function App() {
  return (
    <BrowserRouter>
      <Bootstrap />
      <Routes>
        <Route path="/" element={<Layout />}>
          <Route index element={<Landing />} />
          <Route path="dashboard" element={<Dashboard />} />
          <Route path="companies" element={<Companies />} />
          <Route path="resume" element={<ResumeUpload />} />
          <Route path="company/:companyName" element={<CompanyDetails />} />
        </Route>
      </Routes>
    </BrowserRouter>
  )
}

export default App
