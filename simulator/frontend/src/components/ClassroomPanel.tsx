import { useEffect, useState } from 'react';
import type { User } from '../types';
import { ApiError, api } from '../lib/api';
import type {
  AssignmentDetail,
  AssignmentReport,
  AssignmentSummary,
  ClassDetail,
  ClassSummary,
  InstructorDashboard,
  StudentDashboard,
  SubmissionSummary,
} from '../types';

interface Props {
  user: User;
  onClose: () => void;
  onOpenSession: (sessionId: string) => Promise<void>;
}

function errorMessage(err: unknown): string {
  return err instanceof ApiError ? err.message : 'Something went wrong. Try again.';
}

export function ClassroomPanel({ user, onClose, onOpenSession }: Props) {
  const isInstructor = user.roles.includes('instructor') || user.roles.includes('admin');

  const [classes, setClasses] = useState<ClassSummary[]>([]);
  const [selectedClassId, setSelectedClassId] = useState<string | null>(null);
  const [classDetail, setClassDetail] = useState<ClassDetail | null>(null);
  const [assignments, setAssignments] = useState<AssignmentSummary[]>([]);
  const [selectedAssignmentId, setSelectedAssignmentId] = useState<string | null>(null);
  const [assignmentDetail, setAssignmentDetail] = useState<AssignmentDetail | null>(null);
  const [submissions, setSubmissions] = useState<SubmissionSummary[]>([]);
  const [report, setReport] = useState<AssignmentReport | null>(null);
  const [studentDashboard, setStudentDashboard] = useState<StudentDashboard | null>(null);
  const [instructorDashboard, setInstructorDashboard] = useState<InstructorDashboard | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const [className, setClassName] = useState('');
  const [classDescription, setClassDescription] = useState('');
  const [memberEmail, setMemberEmail] = useState('');
  const [memberRole, setMemberRole] = useState('student');

  const [assignmentTitle, setAssignmentTitle] = useState('');
  const [assignmentDescription, setAssignmentDescription] = useState('');
  const [assignmentInstrument, setAssignmentInstrument] = useState('eurusd');
  const [assignmentDue, setAssignmentDue] = useState('');
  const [assignmentTemplate, setAssignmentTemplate] = useState(false);

  const [gradeAttemptId, setGradeAttemptId] = useState<string | null>(null);
  const [gradeScore, setGradeScore] = useState('');
  const [gradeFeedback, setGradeFeedback] = useState('');

  async function run<T>(action: () => Promise<T>, onSuccess?: (result: T) => void | Promise<void>) {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const result = await action();
      if (onSuccess) await onSuccess(result);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  async function loadInstructor() {
    try {
      setInstructorDashboard(await api.instructorDashboard());
      const list = await api.classes();
      setClasses(list);
      if (list.length > 0 && !selectedClassId) setSelectedClassId(list[0].id);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function loadStudent() {
    try {
      setStudentDashboard(await api.studentDashboard());
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function loadClassDetail(id: string) {
    try {
      setClassDetail(await api.classDetail(id));
      setAssignments(await api.classAssignments(id));
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  async function loadAssignment(id: string) {
    try {
      const detail = await api.assignment(id);
      setAssignmentDetail(detail);
      if (isInstructor) {
        setSubmissions(await api.assignmentSubmissions(id));
        setReport(await api.assignmentReport(id));
      }
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  useEffect(() => {
    if (isInstructor) void loadInstructor();
    void loadStudent();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (selectedClassId) void loadClassDetail(selectedClassId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedClassId]);

  useEffect(() => {
    if (selectedAssignmentId) void loadAssignment(selectedAssignmentId);
    // Reset grading form when the assignment changes.
    setGradeAttemptId(null);
    setGradeScore('');
    setGradeFeedback('');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedAssignmentId]);

  // Reset the selected assignment when the class changes.
  useEffect(() => {
    setSelectedAssignmentId(null);
    setAssignmentDetail(null);
    setSubmissions([]);
    setReport(null);
  }, [selectedClassId]);

  async function createClass() {
    if (!className.trim()) {
      setError('Class name is required.');
      return;
    }
    await run(
      async () => {
        const result = await api.createClass({ name: className.trim(), description: classDescription.trim() || null });
        setClassName('');
        setClassDescription('');
        await loadInstructor();
        setSelectedClassId(result.class.id);
        return `Created class ${result.class.name}.`;
      },
      (msg) => setMessage(msg as string),
    );
  }

  async function addMember() {
    if (!selectedClassId || !memberEmail.trim()) {
      setError('Select a class and enter an email.');
      return;
    }
    await run(
      async () => {
        await api.addClassMember(selectedClassId, { email: memberEmail.trim(), role: memberRole });
        setMemberEmail('');
        await loadClassDetail(selectedClassId);
        return 'Member added.';
      },
      (msg) => setMessage(msg as string),
    );
  }

  async function createAssignment() {
    if (!selectedClassId || !assignmentTitle.trim()) {
      setError('Select a class and enter a title.');
      return;
    }
    await run(
      async () => {
        const result = await api.createAssignment(selectedClassId, {
          title: assignmentTitle.trim(),
          description: assignmentDescription.trim() || null,
          instrument_key: assignmentInstrument,
          due_at: assignmentDue.trim() ? new Date(assignmentDue).toISOString() : null,
          is_template: assignmentTemplate,
        });
        setAssignmentTitle('');
        setAssignmentDescription('');
        setAssignmentDue('');
        setAssignmentTemplate(false);
        await loadClassDetail(selectedClassId);
        setSelectedAssignmentId(result.assignment.id);
        return `Created assignment ${result.assignment.title}.`;
      },
      (msg) => setMessage(msg as string),
    );
  }

  async function publish(id: string) {
    await run(
      async () => {
        await api.publishAssignment(id);
        if (selectedClassId) await loadClassDetail(selectedClassId);
        await loadAssignment(id);
        return 'Assignment published.';
      },
      (msg) => setMessage(msg as string),
    );
  }

  async function close(id: string) {
    await run(
      async () => {
        await api.closeAssignment(id);
        if (selectedClassId) await loadClassDetail(selectedClassId);
        await loadAssignment(id);
        return 'Assignment closed.';
      },
      (msg) => setMessage(msg as string),
    );
  }

  async function participate(id: string) {
    await run(
      async () => {
        const result = await api.participateAssignment(id);
        await onOpenSession(result.session.session.id);
        return 'Assignment session ready.';
      },
      (msg) => setMessage(msg as string),
    );
  }

  async function submit(id: string) {
    await run(
      async () => {
        const result = await api.submitAssignment(id);
        await loadStudent();
        if (selectedAssignmentId === id) await loadAssignment(id);
        return `Submitted. Automated score: ${result.automated_score ?? 'n/a'}.`;
      },
      (msg) => setMessage(msg as string),
    );
  }

  async function grade() {
    if (!selectedAssignmentId || !gradeAttemptId || !gradeScore.trim()) {
      setError('Select an attempt and enter a score.');
      return;
    }
    const score = Number(gradeScore);
    if (Number.isNaN(score)) {
      setError('Score must be a number.');
      return;
    }
    await run(
      async () => {
        await api.gradeAssignment(selectedAssignmentId, gradeAttemptId, {
          manual_score: score,
          feedback: gradeFeedback.trim() || null,
        });
        setGradeAttemptId(null);
        setGradeScore('');
        setGradeFeedback('');
        await loadAssignment(selectedAssignmentId);
        return 'Grade saved.';
      },
      (msg) => setMessage(msg as string),
    );
  }

  async function openInProgress(assignmentId: string) {
    try {
      const detail = await api.assignment(assignmentId);
      if (detail.attempt?.session_id) await onOpenSession(detail.attempt.session_id);
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <section className="panel classroom-panel">
      <div className="panel-heading">
        <h3>Classroom and assignments</h3>
        <button className="btn btn-small btn-ghost" onClick={onClose}>
          Close
        </button>
      </div>

      {error && <div className="inline-error">{error}</div>}
      {message && <div className="admin-ok">{message}</div>}

      {isInstructor && instructorDashboard && (
        <div className="dashboard-strip">
          <b>Instructor dashboard</b>
          <span>{instructorDashboard.classes.length} classes</span>
        </div>
      )}

      {isInstructor && (
        <div className="classroom-grid">
          <div className="classroom-column">
            <h4>Classes</h4>
            <div className="class-list">
              {classes.map((item) => (
                <button
                  key={item.id}
                  className={`class-item ${item.id === selectedClassId ? 'active' : ''}`}
                  onClick={() => setSelectedClassId(item.id)}
                >
                  <b>{item.name}</b>
                  <small>
                    {item.assignment_count ?? 0} assignments · {item.member_count ?? 0} members
                  </small>
                </button>
              ))}
              {classes.length === 0 && <p className="panel-footnote">No classes yet.</p>}
            </div>

            <div className="admin-form">
              <label>
                New class name
                <input value={className} maxLength={120} onChange={(e) => setClassName(e.target.value)} />
              </label>
              <label>
                Description
                <textarea value={classDescription} maxLength={2000} onChange={(e) => setClassDescription(e.target.value)} />
              </label>
              <button className="btn btn-primary" onClick={createClass} disabled={busy}>
                Create class
              </button>
            </div>

            {selectedClassId && (
              <div className="admin-form">
                <label>
                  Add member by email
                  <input value={memberEmail} onChange={(e) => setMemberEmail(e.target.value)} />
                </label>
                <label>
                  Role
                  <select value={memberRole} onChange={(e) => setMemberRole(e.target.value)}>
                    <option value="student">student</option>
                    <option value="assistant">assistant</option>
                    <option value="instructor">instructor</option>
                  </select>
                </label>
                <button className="btn btn-small btn-ghost" onClick={addMember} disabled={busy}>
                  Add member
                </button>
              </div>
            )}

            {classDetail && (
              <div className="table-scroll admin-table">
                <table>
                  <thead>
                    <tr>
                      <th>Member</th>
                      <th>Role</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {classDetail.members.map((member) => (
                      <tr key={member.user_id}>
                        <td>{member.display_name || member.user_id}</td>
                        <td>{member.role}</td>
                        <td>{member.status}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="classroom-column">
            <h4>Assignments</h4>
            {selectedClassId && (
              <div className="admin-form">
                <label>
                  Title
                  <input value={assignmentTitle} maxLength={160} onChange={(e) => setAssignmentTitle(e.target.value)} />
                </label>
                <label>
                  Description
                  <textarea
                    value={assignmentDescription}
                    maxLength={4000}
                    onChange={(e) => setAssignmentDescription(e.target.value)}
                  />
                </label>
                <label>
                  Instrument
                  <select value={assignmentInstrument} onChange={(e) => setAssignmentInstrument(e.target.value)}>
                    <option value="eurusd">EURUSD</option>
                    <option value="v10">V10</option>
                  </select>
                </label>
                <label>
                  Due at (optional)
                  <input type="datetime-local" value={assignmentDue} onChange={(e) => setAssignmentDue(e.target.value)} />
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={assignmentTemplate}
                    onChange={(e) => setAssignmentTemplate(e.target.checked)}
                  />{' '}
                  Template
                </label>
                <button className="btn btn-primary" onClick={createAssignment} disabled={busy}>
                  Create assignment
                </button>
              </div>
            )}

            <div className="assignment-list">
              {assignments.map((assignment) => (
                <button
                  key={assignment.id}
                  className={`assignment-item ${assignment.id === selectedAssignmentId ? 'active' : ''}`}
                  onClick={() => setSelectedAssignmentId(assignment.id)}
                >
                  <b>{assignment.title}</b>
                  <small>
                    {assignment.status}
                    {assignment.due_at ? ` · due ${new Date(assignment.due_at).toLocaleString()}` : ''}
                  </small>
                </button>
              ))}
              {assignments.length === 0 && <p className="panel-footnote">No assignments in this class.</p>}
            </div>

            {assignmentDetail && (
              <div className="assignment-detail">
                <h4>{assignmentDetail.assignment.title}</h4>
                <p className="panel-footnote">{assignmentDetail.assignment.description}</p>
                <div className="summary-row">
                  <span>Status</span>
                  <b>{assignmentDetail.assignment.status}</b>
                </div>
                <div className="summary-row">
                  <span>Instrument</span>
                  <b>{assignmentDetail.assignment.instrument_key}</b>
                </div>
                <div className="summary-row">
                  <span>Dataset</span>
                  <b>{assignmentDetail.assignment.dataset_version}</b>
                </div>
                {assignmentDetail.assignment.status === 'draft' && (
                  <div className="admin-actions">
                    <button className="btn btn-small btn-primary" onClick={() => publish(assignmentDetail.assignment.id)} disabled={busy}>
                      Publish
                    </button>
                  </div>
                )}
                {assignmentDetail.assignment.status === 'published' && (
                  <div className="admin-actions">
                    <button className="btn btn-small btn-ghost danger" onClick={() => close(assignmentDetail.assignment.id)} disabled={busy}>
                      Close
                    </button>
                  </div>
                )}

                {report && (
                  <div className="report-box">
                    <b>Report</b>
                    <div className="summary-row">
                      <span>Participants</span>
                      <b>{report.participants}</b>
                    </div>
                    <div className="summary-row">
                      <span>Submitted</span>
                      <b>{report.submitted}</b>
                    </div>
                    <div className="summary-row">
                      <span>Graded</span>
                      <b>{report.graded}</b>
                    </div>
                    <div className="summary-row">
                      <span>Average score</span>
                      <b>{report.average_score ?? 'n/a'}</b>
                    </div>
                  </div>
                )}

                <div className="table-scroll admin-table">
                  <table>
                    <thead>
                      <tr>
                        <th>Student</th>
                        <th>Status</th>
                        <th>Auto</th>
                        <th>Manual</th>
                        <th>Final</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {submissions.map((submission) => (
                        <tr key={submission.attempt_id}>
                          <td>{submission.display_name || submission.student_user_id}</td>
                          <td>{submission.status}</td>
                          <td>{submission.automated_score ?? 'n/a'}</td>
                          <td>{submission.manual_score ?? 'n/a'}</td>
                          <td>{submission.final_score ?? 'n/a'}</td>
                          <td>
                            {submission.status === 'submitted' && (
                              <button
                                className="btn btn-small btn-ghost"
                                onClick={() => {
                                  setGradeAttemptId(submission.attempt_id);
                                  setGradeScore(String(submission.automated_score ?? ''));
                                }}
                              >
                                Grade
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                      {submissions.length === 0 && (
                        <tr>
                          <td colSpan={6}>No submissions yet.</td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>

                {gradeAttemptId && (
                  <div className="admin-form">
                    <label>
                      Manual score
                      <input value={gradeScore} onChange={(e) => setGradeScore(e.target.value)} />
                    </label>
                    <label>
                      Feedback
                      <textarea value={gradeFeedback} onChange={(e) => setGradeFeedback(e.target.value)} />
                    </label>
                    <button className="btn btn-primary" onClick={grade} disabled={busy}>
                      Save grade
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {!isInstructor && (
        <div className="student-dashboard">
          <h4>My classes</h4>
          <ul>
            {(studentDashboard?.classes || []).map((item) => (
              <li key={item.id}>{item.name}</li>
            ))}
          </ul>
          <h4>My assignments</h4>
          <div className="assignment-list">
            {(studentDashboard?.assignments || []).map((assignment) => (
              <div key={assignment.id} className="assignment-row">
                <div>
                  <b>{assignment.title}</b>
                  <small>
                    {assignment.status} · attempt {assignment.attempt_status}
                    {assignment.final_score !== null && assignment.final_score !== undefined ? ` · score ${assignment.final_score}` : ''}
                  </small>
                </div>
                <div className="admin-actions">
                  {assignment.attempt_status === 'not_started' && (
                    <button className="btn btn-small btn-primary" onClick={() => participate(assignment.id)} disabled={busy}>
                      Start
                    </button>
                  )}
                  {assignment.attempt_status === 'in_progress' && (
                    <>
                      <button className="btn btn-small btn-ghost" onClick={() => openInProgress(assignment.id)}>
                        Open
                      </button>
                      <button className="btn btn-small btn-ghost danger" onClick={() => submit(assignment.id)} disabled={busy}>
                        Submit
                      </button>
                    </>
                  )}
                </div>
              </div>
            ))}
            {(studentDashboard?.assignments || []).length === 0 && <p className="panel-footnote">No assignments assigned.</p>}
          </div>
        </div>
      )}
    </section>
  );
}
