import axios from 'axios'

const devDefaultBaseUrl = 'http://127.0.0.1:8001/api/v1'
const rawBaseUrl =
  import.meta.env.VITE_API_URL ||
  (import.meta.env.DEV ? devDefaultBaseUrl : '/api/v1')
const API_BASE_URL = String(rawBaseUrl).replace(/\/$/, '')

const api = axios.create({
  baseURL: API_BASE_URL,
})

// Add Authorization header and hospital context
api.interceptors.request.use(config => {
  const token = localStorage.getItem('fedcare_token')
  const userRole = localStorage.getItem('fedcare_user_role')
  const hospId = localStorage.getItem('fedcare_hospital_id')
  
  if (token) {
    config.headers['Authorization'] = `Bearer ${token}`
  }
  if (userRole) {
    config.headers['X-User-Role'] = userRole
  }
  if (hospId) {
    config.headers['X-Hospital-Id'] = hospId
  }
  return config
})

export default api
