(function (w) {
  'use strict';

  var TK_ACCESS = 'labora_access_token';
  var TK_REFRESH = 'labora_refresh_token';
  var TK_USER = 'labora_current_user';
  var TK_PERSIST = 'labora_persist_auth';

  function storage() {
    try {
      return localStorage.getItem(TK_PERSIST) === '1' ? localStorage : sessionStorage;
    } catch (_) {
      return sessionStorage;
    }
  }

  function getToken(key) {
    try {
      return sessionStorage.getItem(key) || localStorage.getItem(key) || '';
    } catch (_) {
      return '';
    }
  }

  function setSession(data, remember) {
    try {
      if (remember) localStorage.setItem(TK_PERSIST, '1');
      else localStorage.removeItem(TK_PERSIST);
      var st = remember ? localStorage : sessionStorage;
      var other = remember ? sessionStorage : localStorage;
      [TK_ACCESS, TK_REFRESH, TK_USER].forEach(function (k) {
        other.removeItem(k);
      });
      if (data.access) st.setItem(TK_ACCESS, data.access);
      if (data.refresh) st.setItem(TK_REFRESH, data.refresh);
      if (data.user) st.setItem(TK_USER, JSON.stringify(data.user));
    } catch (_) {}
  }

  function clearSession() {
    try {
      localStorage.removeItem(TK_PERSIST);
      [TK_ACCESS, TK_REFRESH, TK_USER].forEach(function (k) {
        sessionStorage.removeItem(k);
        localStorage.removeItem(k);
      });
    } catch (_) {}
  }

  function roleHome(role) {
    if (role === 'admin') return '/portal/admin/';
    if (role === 'teacher' || role === 'faculty') return '/portal/faculty/';
    return '/portal/student/';
  }

  var refreshingPromise = null;
  function refreshAccess() {
    if (refreshingPromise) return refreshingPromise;
    var ref = getToken(TK_REFRESH);
    if (!ref) return Promise.resolve('');
    refreshingPromise = fetch('/api/auth/refresh/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refresh: ref }),
    })
      .then(function (r) {
        if (!r.ok) throw new Error('refresh_failed');
        return r.json();
      })
      .then(function (j) {
        if (j && j.access) {
          storage().setItem(TK_ACCESS, j.access);
          return j.access;
        }
        throw new Error('no_access');
      })
      .catch(function () {
        clearSession();
        return '';
      })
      .finally(function () {
        refreshingPromise = null;
      });
    return refreshingPromise;
  }

  function parseError(resp, data) {
    if (!data) return 'Request failed (HTTP ' + resp.status + ')';
    if (typeof data === 'string') return data;
    if (data.detail) return typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail);
    var msgs = [];
    Object.keys(data).forEach(function (k) {
      var v = data[k];
      if (Array.isArray(v)) msgs.push(v.join(' '));
      else if (typeof v === 'string') msgs.push(v);
      else if (v && typeof v === 'object') msgs.push(JSON.stringify(v));
    });
    return msgs.join(' ') || 'Request failed (HTTP ' + resp.status + ')';
  }

  function request(url, opts) {
    opts = opts || {};
    var headers = Object.assign({ Accept: 'application/json' }, opts.headers || {});
    var isForm = typeof FormData !== 'undefined' && opts.body instanceof FormData;
    if (!isForm && opts.body && typeof opts.body === 'object' && !(opts.body instanceof Blob)) {
      headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.body);
    }
    var tok = getToken(TK_ACCESS);
    if (tok && !opts.skipAuth) headers['Authorization'] = 'Bearer ' + tok;

    return fetch(url, Object.assign({}, opts, { headers: headers })).then(function (resp) {
      if (resp.status === 401 && !opts._retried && !opts.skipAuth) {
        return refreshAccess().then(function (newTok) {
          if (!newTok) {
            clearSession();
            if (location.pathname !== '/') location.href = '/';
            throw new Error('Session expired. Please sign in again.');
          }
          opts._retried = true;
          return request(url, opts);
        });
      }
      if (opts.rawResponse) {
        if (!resp.ok) {
          return resp.text().then(function (txt) {
            var parsed = null;
            try { parsed = JSON.parse(txt); } catch (_) {}
            var err = new Error(parseError(resp, parsed || txt));
            err.status = resp.status;
            err.data = parsed;
            throw err;
          });
        }
        return resp;
      }
      if (resp.status === 204) return null;
      return resp.text().then(function (txt) {
        var data = null;
        try { data = txt ? JSON.parse(txt) : null; } catch (_) { data = txt; }
        if (!resp.ok) {
          var err = new Error(parseError(resp, data));
          err.status = resp.status;
          err.data = data;
          throw err;
        }
        return data;
      });
    });
  }

  function download(url, fallbackName) {
    return request(url, { method: 'GET', rawResponse: true }).then(function (resp) {
      var cd = resp.headers.get('Content-Disposition') || '';
      var m = /filename="?([^";]+)"?/i.exec(cd);
      var fname = (m && m[1]) || fallbackName || 'download';
      return resp.blob().then(function (blob) {
        return { blob: blob, name: fname, size: blob.size };
      });
    });
  }

  function triggerSave(fileObj) {
    var u = URL.createObjectURL(fileObj.blob);
    var a = document.createElement('a');
    a.href = u;
    a.download = fileObj.name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(u); }, 5000);
  }

  function requireRole(allowed) {
    var tok = getToken(TK_ACCESS);
    if (!tok) {
      location.href = '/';
      return Promise.reject(new Error('Not signed in'));
    }
    return request('/api/auth/me/').then(function (user) {
      storage().setItem(TK_USER, JSON.stringify(user));
      if (allowed && allowed.indexOf(user.role) < 0) {
        location.href = roleHome(user.role);
        throw new Error('Unauthorized role');
      }
      return user;
    }).catch(function (err) {
      if (err && err.status === 401) {
        clearSession();
        location.href = '/';
      }
      throw err;
    });
  }

  function logout() {
    clearSession();
    location.href = '/';
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function initials(n) {
    return String(n || 'U')
      .replace(/^(Dr|Prof|Ms|Mr)\.?\s+/i, '')
      .trim()
      .split(/\s+/)
      .map(function (w) { return w[0] || ''; })
      .slice(0, 2)
      .join('')
      .toUpperCase() || 'U';
  }

  function fmtDate(t) {
    if (!t) return '';
    var d = new Date(t);
    return isNaN(d) ? '' : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  }

  var toastTimer = null;
  function toast(msg, elOrId, ms) {
    var el = typeof elOrId === 'string' ? document.getElementById(elOrId) : (elOrId || document.getElementById('toast'));
    if (!el) return;
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.hidden = true; }, ms || 2800);
  }

  function qs(params) {
    if (!params) return '';
    var parts = [];
    Object.keys(params).forEach(function (k) {
      var v = params[k];
      if (v !== undefined && v !== null && v !== '') {
        parts.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
      }
    });
    return parts.length ? '?' + parts.join('&') : '';
  }

  function fieldErrors(err) {
    var out = { fields: {}, detail: '' };
    var data = err && err.data;
    if (!data || typeof data !== 'object' || Array.isArray(data)) {
      out.detail = (err && err.message) || 'Request failed';
      return out;
    }
    var general = [];
    Object.keys(data).forEach(function (k) {
      var v = data[k];
      var msg = Array.isArray(v) ? v.join(' ') : (typeof v === 'string' ? v : JSON.stringify(v));
      if (k === 'detail' || k === 'non_field_errors') {
        if (msg) general.push(msg);
      } else if (k !== 'errors') {
        out.fields[k] = msg;
      }
    });
    out.detail = general.join(' ') || (Object.keys(out.fields).length ? 'Please check the highlighted fields.' : ((err && err.message) || 'Request failed'));
    return out;
  }

  var adminApi = {
    listBatches: function (params) {
      return request('/api/admin/batches/' + qs(params), { method: 'GET' });
    },
    createBatch: function (data) {
      return request('/api/admin/batches/', { method: 'POST', body: data });
    },
    updateBatch: function (id, data) {
      return request('/api/admin/batches/' + id + '/', { method: 'PATCH', body: data });
    },
    promoteBatch: function (id, semester) {
      return request('/api/admin/batches/' + id + '/promote/', {
        method: 'POST',
        body: semester ? { semester: semester } : {},
      });
    },
    getBatchStudents: function (batchId, params) {
      return request('/api/admin/batches/' + batchId + '/students/' + qs(params), { method: 'GET' });
    },
    addBatchStudents: function (batchId, studentIds, move) {
      return request('/api/admin/batches/' + batchId + '/students/', {
        method: 'POST',
        body: { student_ids: studentIds, move: Boolean(move) },
      });
    },
    removeBatchStudent: function (batchId, studentId) {
      return request('/api/admin/batches/' + batchId + '/students/' + studentId + '/', {
        method: 'DELETE',
      });
    },
    previewBatchImport: function (batchId, file) {
      var fd = new FormData();
      fd.append('file', file);
      fd.append('preview', '1');
      return request('/api/admin/batches/' + batchId + '/students/import/', { method: 'POST', body: fd });
    },
    confirmBatchImport: function (batchId, file) {
      var fd = new FormData();
      fd.append('file', file);
      fd.append('confirm', '1');
      return request('/api/admin/batches/' + batchId + '/students/import/', { method: 'POST', body: fd });
    },
    downloadBatchImportTemplate: function (batchId) {
      return download('/api/admin/batches/' + batchId + '/students/import-template/', 'labora-batch-students-template.xlsx');
    },
    listUnassignedStudents: function (params) {
      return request('/api/admin/students/unassigned/' + qs(params), { method: 'GET' });
    },
    deleteDepartment: function (id, force) {
      return request('/api/departments/' + id + '/' + (force ? '?force=true' : ''), { method: 'DELETE' });
    },
    deleteBatch: function (id, force) {
      return request('/api/admin/batches/' + id + '/' + (force ? '?force=true' : ''), { method: 'DELETE' });
    },
    deleteSubject: function (id) {
      return request('/api/subjects/' + id + '/', { method: 'DELETE' });
    },
    getSubjectMembers: function (subjectId, role) {
      return request('/api/subjects/' + subjectId + '/members/' + qs(role ? { role: role } : null), { method: 'GET' });
    },
    enrollBatchToSubject: function (subjectId, batchId) {
      return request('/api/subjects/' + subjectId + '/enroll-batch/', { method: 'POST', body: { batch_id: batchId } });
    },
    removeSubjectStudent: function (subjectId, studentId) {
      return request('/api/subjects/' + subjectId + '/remove-student/', { method: 'POST', body: { student_id: studentId } });
    },
    deleteUser: function (id) {
      return request('/api/users/' + id + '/', { method: 'DELETE' });
    },
    resendUserInvitation: function (id) {
      return request('/api/users/' + id + '/resend-invitation/', { method: 'POST', body: {} });
    },
    updateCollegeSettings: function (data) {
      return request('/api/college-settings/', { method: 'PATCH', body: data });
    },
    uploadCollegeLogo: function (file) {
      var fd = new FormData();
      fd.append('file', file);
      return request('/api/college-settings/logo/', { method: 'POST', body: fd });
    },
    deleteCollegeLogo: function () {
      return request('/api/college-settings/logo/', { method: 'DELETE' });
    },
    deleteTemplate: function (kind) {
      return request('/api/college-settings/template/?type=' + encodeURIComponent(kind || 'record'), { method: 'DELETE' });
    },
    previewTemplate: function (kind) {
      return request('/api/college-settings/template/?type=' + encodeURIComponent(kind || 'record') + '&preview=1', { method: 'GET' });
    },
    saveTemplateContent: function (kind, html, name) {
      var payload = { type: kind || 'record', html: html };
      if (name) payload.name = name;
      return request('/api/college-settings/template/save-content/', { method: 'POST', body: payload });
    },
    downloadTemplate: function (kind, fallbackName) {
      var k = encodeURIComponent(kind || 'record');
      return download('/api/college-settings/template/?type=' + k + '&download=1', fallbackName || (k + '_template.docx'));
    },
  };

  w.LaboraAPI = {
    getToken: function () { return getToken(TK_ACCESS); },
    setSession: setSession,
    clearSession: clearSession,
    roleHome: roleHome,
    requireRole: requireRole,
    logout: logout,
    request: request,
    get: function (u) { return request(u, { method: 'GET' }); },
    post: function (u, b) { return request(u, { method: 'POST', body: b }); },
    patch: function (u, b) { return request(u, { method: 'PATCH', body: b }); },
    put: function (u, b) { return request(u, { method: 'PUT', body: b }); },
    del: function (u) { return request(u, { method: 'DELETE' }); },
    upload: function (u, formData) { return request(u, { method: 'POST', body: formData }); },
    download: download,
    triggerSave: triggerSave,
    fieldErrors: fieldErrors,
    admin: adminApi,
    esc: esc,
    initials: initials,
    fmtDate: fmtDate,
    toast: toast,
  };
})(window);
