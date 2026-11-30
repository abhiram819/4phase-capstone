import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { api } from './api/client'
import type { Device, DeviceCreate } from './api/client'
import './App.css'

const initialForm: DeviceCreate = {
  device_id: '',
  name: '',
  device_type: 'router',
  ip_address: '',
  status: 'online',
  location: '',
}

function App() {
  const [devices, setDevices] = useState<Device[]>([])
  const [alerts, setAlerts] = useState<Array<{ device_id: string; message: string; timestamp: string }>>([])
  const [form, setForm] = useState(initialForm)
  const [backendStatus, setBackendStatus] = useState<'checking' | 'online' | 'offline'>('checking')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  async function refresh() {
    setLoading(true)
    setError('')
    try {
      const [health, deviceList, alertList] = await Promise.all([
        api.health(),
        api.listDevices(),
        api.listAlerts(),
      ])
      setBackendStatus(health.status === 'ok' ? 'online' : 'offline')
      setDevices(deviceList)
      setAlerts(alertList)
    } catch (caught) {
      setBackendStatus('offline')
      setError(caught instanceof Error ? caught.message : 'Unable to reach the API')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void api.health()
      .then(async (health) => {
        const [deviceList, alertList] = await Promise.all([api.listDevices(), api.listAlerts()])
        setBackendStatus(health.status === 'ok' ? 'online' : 'offline')
        setDevices(deviceList)
        setAlerts(alertList)
        setLoading(false)
      })
      .catch((caught) => {
        setBackendStatus('offline')
        setError(caught instanceof Error ? caught.message : 'Unable to reach the API')
        setLoading(false)
      })
  }, [])

  async function registerDevice(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError('')
    try {
      await api.createDevice({ ...form, location: form.location || null })
      setForm(initialForm)
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Unable to register device')
    }
  }

  async function changeStatus(deviceId: string, status: 'online' | 'offline') {
    setError('')
    try {
      await api.updateStatus(deviceId, status)
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Unable to update status')
    }
  }

  const onlineCount = devices.filter((device) => device.status === 'online').length

  return (
    <main className="app-shell">
      <header className="topbar">
        <div>
          <p className="eyebrow">Network operations</p>
          <h1>NetPulse</h1>
        </div>
        <button className="status-button" type="button" onClick={() => void refresh()}>
          <span className={`status-dot ${backendStatus}`} />
          API {backendStatus}
        </button>
      </header>

      {error && <div className="notice error" role="alert">{error}</div>}

      <section className="metrics" aria-label="Network summary">
        <article><span>Devices</span><strong>{devices.length}</strong></article>
        <article><span>Online</span><strong>{onlineCount}</strong></article>
        <article><span>Alerts</span><strong>{alerts.length}</strong></article>
      </section>

      <section className="workspace">
        <aside className="panel register-panel">
          <div className="panel-heading"><p className="eyebrow">Inventory</p><h2>Register device</h2></div>
          <form onSubmit={registerDevice}>
            <label>Device ID<input required value={form.device_id} onChange={(event) => setForm({ ...form, device_id: event.target.value })} placeholder="RTR-101" /></label>
            <label>Name<input required value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} placeholder="Branch Router" /></label>
            <div className="field-grid">
              <label>Type<select value={form.device_type} onChange={(event) => setForm({ ...form, device_type: event.target.value as DeviceCreate['device_type'] })}><option value="router">Router</option><option value="switch">Switch</option><option value="server">Server</option></select></label>
              <label>Status<select value={form.status} onChange={(event) => setForm({ ...form, status: event.target.value as DeviceCreate['status'] })}><option value="online">Online</option><option value="offline">Offline</option></select></label>
            </div>
            <label>IPv4 address<input required value={form.ip_address} onChange={(event) => setForm({ ...form, ip_address: event.target.value })} placeholder="192.168.10.1" /></label>
            <label>Location<input value={form.location ?? ''} onChange={(event) => setForm({ ...form, location: event.target.value })} placeholder="Branch 01" /></label>
            <button className="primary-button" type="submit">Register device</button>
          </form>
        </aside>

        <section className="panel inventory-panel">
          <div className="panel-heading row-heading"><div><p className="eyebrow">Live inventory</p><h2>Devices</h2></div><button className="icon-button" type="button" onClick={() => void refresh()} aria-label="Refresh devices">↻</button></div>
          {loading ? <p className="empty-state">Loading devices...</p> : devices.length === 0 ? <p className="empty-state">No devices registered.</p> : (
            <div className="device-table">
              <div className="table-head"><span>Device</span><span>Type</span><span>Address</span><span>Status</span><span>Action</span></div>
              {devices.map((device) => (
                <div className="table-row" key={device.device_id}>
                  <div><strong>{device.name}</strong><small>{device.device_id}</small></div>
                  <span className="type-label">{device.device_type}</span>
                  <span>{device.ip_address}</span>
                  <span className={`device-status ${device.status}`}><i />{device.status}</span>
                  <button className="compact-button" type="button" onClick={() => void changeStatus(device.device_id, device.status === 'online' ? 'offline' : 'online')}>{device.status === 'online' ? 'Set offline' : 'Set online'}</button>
                </div>
              ))}
            </div>
          )}
        </section>
      </section>

      <section className="panel alerts-panel">
        <div className="panel-heading"><p className="eyebrow">Event log</p><h2>Offline alerts</h2></div>
        {alerts.length === 0 ? <p className="empty-state">No alerts recorded.</p> : <div className="alert-list">{alerts.map((alert, index) => <article key={`${alert.device_id}-${alert.timestamp}-${index}`}><span className="alert-mark">!</span><div><strong>{alert.device_id}</strong><p>{alert.message}</p></div><time>{new Date(alert.timestamp).toLocaleString()}</time></article>)}</div>}
      </section>
    </main>
  )
}

export default App
