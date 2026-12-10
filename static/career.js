/* 智能求职页。沿用控制台的认证 fetch 和消息提示。 */
(() => {
  const $ = id => document.getElementById(id);
  let recommendation = null;
  let recommendationSelected = false;
  let loaded = false;
  const message = (value, error = false) => {
    $('careerMessage').textContent = value;
    $('careerMessage').className = error ? 'career-error' : '';
  };
  async function api(path, method = 'GET', payload) {
    const opts = {method};
    if (payload !== undefined) {
      opts.headers = {'Content-Type': 'application/json'};
      opts.body = JSON.stringify(payload);
    }
    const response = await fetch(path, opts);
    const data = await response.json();
    if (!response.ok) {
      const detail = typeof data.detail === 'string' ? data.detail : '填写内容有误，请检查表单。';
      throw new Error(detail);
    }
    return data;
  }
  async function busy(id, callback) {
    $(id).disabled = true;
    try { await callback(); } catch (error) { message(error.message, true); }
    finally { $(id).disabled = false; }
  }
  function renderRecommendations(data, stale = false) {
    recommendation = data;
    const target = $('careerRecommendations');
    target.replaceChildren();
    if (!data) {
      target.textContent = '提供简历后点击“分析适合的岗位”，查看推荐理由、简历依据和待补条件。也可以直接填写岗位关键词。';
      return;
    }
    const summary = document.createElement('p');
    summary.className = 'career-note';
    summary.textContent = stale ? '简历已变化，以下为历史建议。请重新分析。' : data.profile_summary;
    target.append(summary);
    (data.roles || []).forEach((role, index) => {
      const row = document.createElement('label');
      row.className = 'career-role';
      const check = document.createElement('input');
      check.type = 'checkbox'; check.checked = !stale && index < 3; check.disabled = stale;
      check.dataset.roleIndex = String(index);
      const body = document.createElement('div');
      const title = document.createElement('h4'); title.textContent = role.title; body.append(title);
      const reason = document.createElement('p'); reason.textContent = role.reason; body.append(reason);
      const keywords = document.createElement('p'); keywords.textContent = '搜索词：' + role.keywords.join('、'); body.append(keywords);
      role.evidence.forEach(quote => { const el = document.createElement('blockquote'); el.className = 'career-evidence'; el.textContent = quote; body.append(el); });
      if (role.gaps.length) { const gap = document.createElement('p'); gap.textContent = '待补条件：' + role.gaps.join('；'); body.append(gap); }
      const score = document.createElement('div'); score.className = 'career-score'; score.textContent = role.score;
      const caption = document.createElement('small'); caption.textContent = '匹配建议分'; score.append(caption);
      row.append(check, body, score); target.append(row);
    });
    if (data.questions?.length) { const el = document.createElement('p'); el.className = 'career-note'; el.textContent = '还需你补充：' + data.questions.join('；'); target.append(el); }
  }
  async function loadPlan() {
    const data = await api('/api/career/plan');
    $('careerResumeStatus').textContent = data.has_resume ? '当前简历：' + data.resume_name : '尚未提供简历';
    $('careerPreferences').value = data.preferences;
    $('careerKeywords').value = data.keywords.join('\n');
    $('careerCity').replaceChildren(...data.cities.map(city => { const option = document.createElement('option'); option.value = city; option.textContent = city; return option; }));
    $('careerCity').value = data.city;
    $('careerMode').value = data.application_mode;
    $('careerMinScore').value = data.min_score;
    $('careerDailyLimit').value = data.daily_limit;
    $('careerBossResumeName').value = data.boss_resume_name;
    for (const [id, key] of [['careerAutoReply','auto_reply'], ['careerSendResume','send_resume'], ['careerWechat','exchange_wechat'], ['careerPhone','exchange_phone']]) $(id).checked = data[key];
    renderRecommendations(data.recommendation, data.recommendation_stale);
    recommendationSelected = false;
    loaded = true;
  }
  async function uploadFile() {
    const file = $('careerResumeFile').files[0];
    if (!file) throw new Error('请先选择简历文件。');
    message('正在读取简历…');
    const form = new FormData(); form.append('file', file);
    const response = await fetch('/api/resumes', {method: 'POST', body: form});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || '简历读取失败');
    await api('/api/resumes/' + result.id + '/activate', 'PUT');
    $('careerResumeText').value = '';
    $('careerResumeStatus').textContent = '当前简历：' + file.name + '（' + result.text_length + '字）';
    recommendationSelected = false;
    message('简历已保存，用于岗位分析。发送给招聘方的附件请先在 BOSS 账号中上传。');
  }
  async function analyze() {
    const text = $('careerResumeText').value.trim();
    if (text) await api('/api/career/resume', 'PUT', {text});
    message('正在根据简历分析求职方向…');
    const result = await api('/api/career/recommend', 'POST', {preferences: $('careerPreferences').value});
    $('careerResumeText').value = '';
    $('careerResumeStatus').textContent = '当前简历：' + (result.resume_name || '已保存的简历');
    renderRecommendations(result);
    message('已生成建议。勾选方向后点击“采用勾选的搜索词”，也可以手动修改。');
  }
  function useKeywords() {
    if (!recommendation) throw new Error('请先分析适合的岗位。');
    const indexes = [...$('careerRecommendations').querySelectorAll('input:checked')].map(input => Number(input.dataset.roleIndex));
    if (!indexes.length) throw new Error('请至少勾选一个推荐方向。');
    $('careerKeywords').value = [...new Set(indexes.flatMap(index => recommendation.roles[index].keywords))].join('\n');
    recommendationSelected = true;
    message('搜索词已填入右侧表单，保存求职方案后生效。');
  }
  async function savePlan() {
    if ($('careerResumeText').value.trim()) {
      await api('/api/career/resume', 'PUT', {text: $('careerResumeText').value.trim()});
      $('careerResumeText').value = '';
    }
    const keywords = $('careerKeywords').value.split(/[\n,，]/).map(k => k.trim()).filter(Boolean);
    const data = await api('/api/career/plan', 'PUT', {
      keywords, city: $('careerCity').value, preferences: $('careerPreferences').value,
      application_mode: $('careerMode').value, auto_reply: $('careerAutoReply').checked,
      send_resume: $('careerSendResume').checked, exchange_wechat: $('careerWechat').checked,
      exchange_phone: $('careerPhone').checked, min_score: Number($('careerMinScore').value),
      daily_limit: Number($('careerDailyLimit').value), boss_resume_name: $('careerBossResumeName').value,
      resume_hash: recommendationSelected && recommendation ? recommendation.resume_hash : '',
    });
    message(data.message);
    $('searchKeyword').value = keywords.join(',');
    if (![...$('searchCity').options].some(o => o.value === $('careerCity').value)) {
      const option = document.createElement('option'); option.value = $('careerCity').value; option.textContent = option.value; $('searchCity').append(option);
    }
    $('searchCity').value = $('careerCity').value;
    if (typeof refreshStatus === 'function') refreshStatus();
  }
  window.careerDraft = async () => {
    if (!activeConvId) return showToast('请先选择会话', 'error');
    try { const data = await api('/api/career/conversations/' + activeConvId + '/draft', 'POST'); $('chatInput').value = data.reply; $('chatInput').focus(); }
    catch (error) { showToast(error.message, 'error'); }
  };
  window.careerAction = async action => {
    if (!activeConvId) return showToast('请先选择会话', 'error');
    try { const data = await api('/api/career/conversations/' + activeConvId + '/action', 'POST', {action}); showToast(data.message, data.status === 'unconfirmed' ? 'error' : 'success'); }
    catch (error) { showToast(error.message, 'error'); }
  };
  document.addEventListener('DOMContentLoaded', () => {
    $('careerUpload').addEventListener('click', () => busy('careerUpload', uploadFile));
    $('careerAnalyze').addEventListener('click', () => busy('careerAnalyze', analyze));
    $('careerUse').addEventListener('click', () => { try { useKeywords(); } catch (error) { message(error.message, true); } });
    $('careerSave').addEventListener('click', () => busy('careerSave', savePlan));
    $('careerModelTest').addEventListener('click', () => busy('careerModelTest', async () => { message('正在测试模型连接…'); const data = await api('/api/career/model/test', 'POST'); message('模型连接成功：' + data.model); }));
    document.querySelector('[data-tab=career]').addEventListener('click', () => { if (!loaded) loadPlan().catch(error => message(error.message, true)); });
    $('careerKeywords').addEventListener('input', () => { recommendationSelected = false; });
    loadPlan().then(() => { if (location.hash === '#career' || !$('careerKeywords').value) switchTab('career'); }).catch(error => message(error.message, true));
  });
})();
