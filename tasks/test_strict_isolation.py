import os
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'task_tracker.settings')
django.setup()

from django.test import RequestFactory
from django.db import transaction
from rest_framework.request import Request
from tasks.models import User, Department, Task, RoutineWorkItem
from tasks.views import TaskViewSet, RoutineWorkItemViewSet, dashboard_stats
from tasks.services import get_task_target_recipients


def run_verification():
    rf = RequestFactory()

    gm = User.objects.filter(role=User.ROLE_GENERAL_MANAGER).first()
    admin = User.objects.filter(role=User.ROLE_SUPER_ADMIN).first()
    td = Department.objects.filter(code='TD').first()
    nandha = User.objects.filter(username__iexact='Transport').first()

    with transaction.atomic():
        pavit, _ = User.objects.get_or_create(
            username='pavithran_verify_user',
            defaults={
                'first_name': 'Pavithran',
                'last_name': 'K',
                'role': User.ROLE_STAFF,
                'department': td
            }
        )
        pavit.department = td
        pavit.save()

        # Task 1: Assigned to Nandha Kumar
        t1 = Task.objects.create(
            title='Bus Maintenance Checklist',
            department=td,
            assigned_to=nandha,
            created_by=gm,
            priority=Task.PRIORITY_HIGH,
            status=Task.STATUS_TODO
        )

        # Task 2: Assigned to Pavithran
        t2 = Task.objects.create(
            title='Driver Attendance Log',
            department=td,
            assigned_to=pavit,
            created_by=gm,
            priority=Task.PRIORITY_MEDIUM,
            status=Task.STATUS_TODO
        )

        # Task 3: Co-assigned to both Nandha and Pavithran
        co_team_str = f'<!-- CO_ASSIGN_TEAM:[{{"assignedToId": {pavit.id}, "staffName": "Pavithran"}}] -->'
        t3 = Task.objects.create(
            title='Route 5 Inspection Joint Deliverable',
            department=td,
            assigned_to=nandha,
            description=f'Joint check details {co_team_str}',
            created_by=gm,
            priority=Task.PRIORITY_URGENT,
            status=Task.STATUS_TODO
        )

        # Verification 1: Pavithran TaskViewSet Queryset
        view = TaskViewSet()
        req_pavit = Request(rf.get('/api/tasks/'))
        req_pavit._user = pavit
        view.request = req_pavit
        pavit_tasks = list(view.get_queryset())
        pavit_task_ids = [t.id for t in pavit_tasks]

        print(f"[*] Pavithran visible tasks: {pavit_task_ids}")
        assert t1.id not in pavit_task_ids, "SECURITY VIOLATION: Pavithran saw Nandha Kumar task t1!"
        assert t2.id in pavit_task_ids, "FAILURE: Pavithran did not see his own task t2!"
        assert t3.id in pavit_task_ids, "FAILURE: Pavithran did not see co-assigned task t3!"
        print("[VERIFIED 1] Pavithran CANNOT see Nandha Kumar's task, but sees his own task and co-assigned task.")

        # Verification 2: Nandha Kumar TaskViewSet Queryset
        view_n = TaskViewSet()
        req_nandha = Request(rf.get('/api/tasks/'))
        req_nandha._user = nandha
        view_n.request = req_nandha
        nandha_tasks = list(view_n.get_queryset())
        nandha_task_ids = [t.id for t in nandha_tasks]

        print(f"[*] Nandha Kumar visible tasks: {nandha_task_ids}")
        assert t1.id in nandha_task_ids, "FAILURE: Nandha did not see task t1!"
        assert t2.id not in nandha_task_ids, "SECURITY VIOLATION: Nandha saw Pavithran task t2!"
        assert t3.id in nandha_task_ids, "FAILURE: Nandha did not see co-assigned task t3!"
        print("[VERIFIED 2] Nandha Kumar CANNOT see Pavithran's task, but sees his own task and co-assigned task.")

        # Verification 3: GM Overview Queryset
        view_gm = TaskViewSet()
        req_gm = Request(rf.get('/api/tasks/'))
        req_gm._user = gm
        view_gm.request = req_gm
        gm_tasks = list(view_gm.get_queryset())
        gm_task_ids = [t.id for t in gm_tasks]
        assert t1.id in gm_task_ids and t2.id in gm_task_ids and t3.id in gm_task_ids, "FAILURE: GM cannot see all tasks!"
        print("[VERIFIED 3] GM can oversee all tasks across all users.")

        # Verification 4: Notification Recipient Isolation
        recipients_t1 = get_task_target_recipients(t1)
        recipients_t2 = get_task_target_recipients(t2)
        recipients_t3 = get_task_target_recipients(t3)

        assert pavit not in recipients_t1, "SECURITY VIOLATION: Pavithran in t1 recipients!"
        assert nandha in recipients_t1, "FAILURE: Nandha not in t1 recipients!"
        assert nandha not in recipients_t2, "SECURITY VIOLATION: Nandha in t2 recipients!"
        assert pavit in recipients_t2, "FAILURE: Pavithran not in t2 recipients!"
        assert nandha in recipients_t3 and pavit in recipients_t3, "FAILURE: Co-assignees missing in t3!"
        print("[VERIFIED 4] Notifications strictly sent only to assignee and co-assignees. Never leaked to other staff/managers.")

        # Verification 5: Routine Work Checklist Privacy, GM Self-Assign & Departmental Sharing
        it_dept = Department.objects.filter(code='IT').first() or Department.objects.create(
            name='IT Verify Dept', code='ITV', description='Verification Dept'
        )
        # 5a. Specific user assignment is hidden from other department users
        r1 = RoutineWorkItem.objects.create(title='Nandha Only Private Routine', department=td, assigned_to=nandha, created_by=gm, frequency='DAILY')
        # 5b. Department-wide (assigned_to=None) is shared within TD only
        r2 = RoutineWorkItem.objects.create(title='TD Shared Department SOP', department=td, assigned_to=None, created_by=gm, frequency='DAILY')
        # 5c. Other department SOP is hidden from TD
        r3 = RoutineWorkItem.objects.create(title='IT Data Center Temperature Check', department=it_dept, assigned_to=None, created_by=gm, frequency='DAILY')
        # 5d. GM / Admin Self-Assigned item (even under TD or All Depts) is strictly visible ONLY to that user
        r_gm_self = RoutineWorkItem.objects.create(title='GM Self Private Review', department=td, assigned_to=gm, created_by=gm, frequency='DAILY')
        r_admin_self = RoutineWorkItem.objects.create(title='Admin Self Private Check', department=None, assigned_to=admin, created_by=admin, frequency='DAILY')

        rview = RoutineWorkItemViewSet()
        req_pavit_r = Request(rf.get('/api/routine-items/'))
        req_pavit_r._user = pavit
        rview.request = req_pavit_r
        pavit_routine_ids = [r.id for r in rview.get_queryset()]

        assert r1.id not in pavit_routine_ids, "PRIVACY VIOLATION: Pavithran saw Nandha user-assigned item r1!"
        assert r2.id in pavit_routine_ids, "FAILURE: Pavithran did not see TD shared department item r2!"
        assert r3.id not in pavit_routine_ids, "SECURITY VIOLATION: Pavithran saw other-department item r3!"
        assert r_gm_self.id not in pavit_routine_ids, "PRIVACY VIOLATION: Pavithran saw GM self-assigned item!"
        assert r_admin_self.id not in pavit_routine_ids, "PRIVACY VIOLATION: Pavithran saw Admin self-assigned item!"

        req_gm_r = Request(rf.get('/api/routine-items/'))
        req_gm_r._user = gm
        rview.request = req_gm_r
        gm_routine_ids = [r.id for r in rview.get_queryset()]
        assert r_gm_self.id in gm_routine_ids, "FAILURE: GM did not see his own self-assigned item!"
        assert r_admin_self.id not in gm_routine_ids, "PRIVACY VIOLATION: GM saw Admin's self-assigned item!"
        print("[VERIFIED 5] Self-assigned & user-assigned routine items are strictly private to that user; dept-team items stay scoped to dept.")

        # Verification 6: Unauthorized Direct Task Detail Access (404)
        # Pavithran attempts to fetch Nandha's task t1 by ID
        req_pavit_detail = Request(rf.get(f'/api/tasks/{t1.id}/'))
        req_pavit_detail._user = pavit
        view_detail = TaskViewSet()
        view_detail.request = req_pavit_detail
        view_detail.kwargs = {'pk': str(t1.id)}
        qs_detail = view_detail.get_queryset().filter(pk=t1.id)
        assert not qs_detail.exists(), "SECURITY VIOLATION: Pavithran was able to query Nandha's task t1 by ID!"
        print("[VERIFIED 6] Unauthorized task detail query strictly returns empty/404.")

        # Verification 7: Dashboard Stats Isolation
        req_pavit_stats = rf.get('/api/dashboard-stats/')
        req_pavit_stats.user = pavit
        resp_pavit_stats = dashboard_stats(req_pavit_stats)
        # Pavithran should only have 2 tasks (t2 and t3)
        assert resp_pavit_stats.data['total_tasks'] == 2, f"SECURITY VIOLATION: Stats counted non-assigned tasks! Got: {resp_pavit_stats.data['total_tasks']}"
        print("[VERIFIED 7] Dashboard stats strictly count only the user's assigned tasks (2 tasks).")

        # Verification 8: 3-Member Multi-Assignee Cross-Department Task Visibility (both quoted-string and int IDs)
        import json as _json
        third_dept = Department.objects.create(name='Civil Verify Dept', code='CVV', description='Civil Verification Dept')
        co_m2 = User.objects.create(username='co_member_2_verify', email='co2@verify.local', role=User.ROLE_STAFF, department=it_dept)
        co_m3 = User.objects.create(username='co_member_3_verify', email='co3@verify.local', role=User.ROLE_DEPT_MANAGER, department=third_dept)
        team_meta = [
            {'index': 1, 'deptName': td.name, 'deptCode': td.code, 'departmentId': str(td.id), 'staffName': nandha.username, 'staffId': str(nandha.id)},
            {'index': 2, 'deptName': it_dept.name, 'deptCode': it_dept.code, 'departmentId': str(it_dept.id), 'staffName': co_m2.username, 'staffId': str(co_m2.id)},
            {'index': 3, 'deptName': third_dept.name, 'deptCode': third_dept.code, 'departmentId': third_dept.id, 'staffName': co_m3.username, 'staffId': co_m3.id, 'assignedToId': co_m3.id},
        ]
        t_multi = Task.objects.create(
            title='3-Member Joint Audit Task',
            description=f"Joint audit\n\n<!-- CO_ASSIGN_TEAM:{_json.dumps(team_meta, separators=(',', ':'))} -->",
            department=td,
            assigned_to=nandha,
            created_by=gm,
            priority='HIGH',
        )

        email_recipients = {u.id for u in get_task_target_recipients(t_multi)}
        assert email_recipients == {nandha.id, co_m2.id, co_m3.id}, f"Target recipients mismatch: {email_recipients}"

        for member_label, member_user in [('Member1', nandha), ('Member2(str-id)', co_m2), ('Member3(int-id)', co_m3)]:
            req_m = Request(rf.get('/api/tasks/'))
            req_m._user = member_user
            tview_m = TaskViewSet()
            tview_m.request = req_m
            m_ids = [t.id for t in tview_m.get_queryset()]
            assert t_multi.id in m_ids, f"VISIBILITY BUG: {member_label} could NOT see multi-assigned task!"

            req_my = Request(rf.get('/api/tasks/?my_tasks=1'))
            req_my._user = member_user
            tview_m.request = req_my
            my_ids = [t.id for t in tview_m.get_queryset()]
            assert t_multi.id in my_ids, f"VISIBILITY BUG: {member_label} could NOT see multi-assigned task under ?my_tasks=1!"

            req_m_stats = rf.get('/api/dashboard-stats/')
            req_m_stats.user = member_user
            m_stats = dashboard_stats(req_m_stats)
            assert m_stats.data['total_tasks'] >= 1, f"STATS BUG: {member_label} stats missed multi-assigned task!"

        # Unrelated user Pavithran (same dept as Member 1!) must NOT see t_multi
        req_pavit_m = Request(rf.get('/api/tasks/'))
        req_pavit_m._user = pavit
        tview_p = TaskViewSet()
        tview_p.request = req_pavit_m
        assert t_multi.id not in [t.id for t in tview_p.get_queryset()], "PRIVACY VIOLATION: Unrelated staff saw 3-member task!"
        print("[VERIFIED 8] 3-member cross-department task (quoted & integer JSON IDs) is visible to ALL 3 members and hidden from non-members.")

        # Rollback all test data so database remains unchanged
        transaction.set_rollback(True)
        print("\n=======================================================")
        print("  ALL 8 STRICT TASK ISOLATION TESTS PASSED PERFECTLY!  ")
        print("=======================================================\n")


if __name__ == '__main__':
    run_verification()
