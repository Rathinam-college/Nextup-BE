from django.core.management.base import BaseCommand
from tasks.models import Department, RoutineWorkItem, Task, User


INSTITUTIONAL_ROUTINES = [
    # CCTV & ASSEST (1)
    {
        'dept_code': 'CCTV',
        'title': 'Campus Perimeter Security Log, CCTV Live Feeds & Night Patrol Handover',
        'description': 'Review all campus CCTV camera streams, log visitor vehicles, inspect main entrance and rear gates, and verify night patrol handover ledger.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': '06:00 PM Daily',
        'target_count': 64,
        'unit': 'cameras',
    },
    # Transport Department (6)
    {
        'dept_code': 'TD',
        'title': 'Morning Bus Pre-Trip Mechanical & Safety Inspection',
        'description': 'Verify engine oil level, radiator coolant, tire pressure, wiper blades, emergency exit door, and first-aid kit before morning departure.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_URGENT,
        'target_time': '06:30 AM Daily',
        'target_count': 30,
        'unit': 'buses',
    },
    {
        'dept_code': 'TD',
        'title': 'Bus Route GPS Tracking & Speed Governor Compliance Audit',
        'description': 'Monitor live GPS feeds across all student pickup routes, flag any over-speed alerts above 60 km/h, and verify schedule adherence.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': '09:30 AM Daily',
        'target_count': 30,
        'unit': 'routes',
    },
    {
        'dept_code': 'TD',
        'title': 'Driver Breath Analyzer & Duty Fitness Verification',
        'description': 'Conduct morning breath analyzer screening and uniform/badge verification for all duty bus and cab drivers prior to key handover.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_URGENT,
        'target_time': '06:15 AM Daily',
        'target_count': 30,
        'unit': 'drivers',
    },
    {
        'dept_code': 'TD',
        'title': 'Diesel Sump Stock & Fleet Fuel Economy Reconciliation Log',
        'description': 'Measure underground diesel storage sump dipstick level, reconcile fuel pump dispensing meter against bus mileage logs.',
        'frequency': RoutineWorkItem.FREQUENCY_WEEKLY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': 'Every Saturday',
        'target_count': 1,
        'unit': 'audit',
    },
    {
        'dept_code': 'TD',
        'title': 'Bus Periodic Maintenance, Brake & Clutch Fitness Overhaul',
        'description': 'Complete preventive servicing check for brake pads, clutch play, suspension bush, and battery gravity across all fleet vehicles.',
        'frequency': RoutineWorkItem.FREQUENCY_MONTHLY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': '1st of Month',
        'target_count': 30,
        'unit': 'vehicles',
    },
    {
        'dept_code': 'TD',
        'title': 'Comprehensive Campus Fleet Insurance, Permit & RTO Fitness Renewal Audit',
        'description': 'Audit FC certificates, road tax receipts, pollution emission certificates, and comprehensive insurance policies for every college vehicle.',
        'frequency': RoutineWorkItem.FREQUENCY_YEARLY,
        'priority': Task.PRIORITY_URGENT,
        'target_time': 'Annual Compliance',
        'target_count': 30,
        'unit': 'permits',
    },
    # Food Department (2)
    {
        'dept_code': 'FD',
        'title': 'Student Mess Kitchen Hygiene & Cold Food Storage Inspection',
        'description': 'Inspect kitchen cooking surfaces, raw vegetable washing bay, cold storage temperature, FIFO dry store expiry dates, and staff hairnets/gloves.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': '07:30 AM Daily',
        'target_count': 3,
        'unit': 'kitchens',
    },
    {
        'dept_code': 'FD',
        'title': 'Dining Hall Sanitization & Drinking Water Cooler Clearance',
        'description': 'Verify dining hall floor/table sanitization after meals, waste bin clearance, handwash soap dispensers, and dining water cooler TDS levels.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_MEDIUM,
        'target_time': '02:30 PM Daily',
        'target_count': 4,
        'unit': 'halls',
    },
    # Hostel Department (2)
    {
        'dept_code': 'HD',
        'title': 'Hostel Block Corridors & RO Drinking Water Dispenser Hygiene Check',
        'description': 'Inspect corridor lighting, restroom cleanliness, hot water solar/heater status, and RO drinking water TDS across Boys & Girls hostel blocks.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': '10:00 AM Daily',
        'target_count': 6,
        'unit': 'blocks',
    },
    {
        'dept_code': 'HD',
        'title': 'Hostel Night Roll Call, Attendance Ledger & Warden Incident Report',
        'description': 'Verify late-entry register, biometric/manual student attendance tally, out-pass approvals, and submit daily warden summary report.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_URGENT,
        'target_time': '09:30 PM Daily',
        'target_count': 6,
        'unit': 'blocks',
    },
    # Operation & Infra (2)
    {
        'dept_code': 'OI',
        'title': 'Campus Water Pumps, Overhead Tank Levels & Pressure Check',
        'description': 'Inspect main sump water level, run primary and standby booster pumps, and verify overhead tank pressure readouts across all academic & hostel blocks.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': '08:30 AM Daily',
        'target_count': 8,
        'unit': 'tanks',
    },
    {
        'dept_code': 'OI',
        'title': 'Campus Fire Fighting System, Hydrant Pumps & Extinguisher Testing',
        'description': 'Inspect fire hydrant line pressure gauges, jockey pump auto-start test, fire extinguisher pressure pins, and expiry tags campus-wide.',
        'frequency': RoutineWorkItem.FREQUENCY_MONTHLY,
        'priority': Task.PRIORITY_URGENT,
        'target_time': '5th of Month',
        'target_count': 45,
        'unit': 'extinguishers',
    },
    # Information Technology (2)
    {
        'dept_code': 'IT',
        'title': 'Main Data Center & Server Switch Room Temperature & Network Uplink Check',
        'description': 'Check server rack cooling temperature (18-22 C), ISP leased line uplink health, core firewall throughput, and online UPS battery backup load.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_URGENT,
        'target_time': '09:00 AM Daily',
        'target_count': 4,
        'unit': 'racks',
    },
    {
        'dept_code': 'IT',
        'title': 'Enterprise Database & Cloud Offsite Backup Verification',
        'description': 'Verify automated PostgreSQL database snapshots, check cloud backup integrity hash, and test point-in-time recovery logs.',
        'frequency': RoutineWorkItem.FREQUENCY_WEEKLY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': 'Every Saturday',
        'target_count': 3,
        'unit': 'backups',
    },
    # Quality Management System (2)
    {
        'dept_code': 'QMS',
        'title': 'Internal Quality Assurance Cell (IQAC) NAAC & NBA Compliance Audit',
        'description': 'Review academic & operational KPI documentation, event impact reports, and metric evidence folders against IQAC benchmarks.',
        'frequency': RoutineWorkItem.FREQUENCY_MONTHLY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': '15th of Month',
        'target_count': 10,
        'unit': 'files',
    },
    {
        'dept_code': 'QMS',
        'title': 'Academic Course Files & Faculty Lesson Plan Completion Audit',
        'description': 'Audit department course files, syllabus coverage tracker, continuous assessment records, and faculty mentoring logs.',
        'frequency': RoutineWorkItem.FREQUENCY_MONTHLY,
        'priority': Task.PRIORITY_MEDIUM,
        'target_time': '25th of Month',
        'target_count': 12,
        'unit': 'depts',
    },
    # Main Store (1)
    {
        'dept_code': 'MS',
        'title': 'Central Store Consumables Inventory Requisition & Physical Stock Reconciliation',
        'description': 'Verify fast-moving consumables physical bin cards against stock register, flag below-minimum reorder items, and reconcile issue slips.',
        'frequency': RoutineWorkItem.FREQUENCY_WEEKLY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': 'Every Friday',
        'target_count': 1,
        'unit': 'audit',
    },
    # Purchase Department (3)
    {
        'dept_code': 'PD',
        'title': 'Pending Purchase Order Vendor Dispatch Tracking & Delivery Clearance',
        'description': 'Follow up on open approved POs with overdue delivery dates, coordinate gate inward clearance, and update expected arrival timeline.',
        'frequency': RoutineWorkItem.FREQUENCY_DAILY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': '11:00 AM Daily',
        'target_count': 10,
        'unit': 'POs',
    },
    {
        'dept_code': 'PD',
        'title': 'Vendor Payment Invoices & Material Inward Receipt Reconciliation',
        'description': 'Cross-match vendor GST invoices against Stores GRN receipts and forward cleared three-way-matched packets for accounts settlement.',
        'frequency': RoutineWorkItem.FREQUENCY_WEEKLY,
        'priority': Task.PRIORITY_HIGH,
        'target_time': 'Every Thursday',
        'target_count': 15,
        'unit': 'invoices',
    },
    {
        'dept_code': 'PD',
        'title': 'Monthly Vendor SLA Performance & Rate Contract Review',
        'description': 'Evaluate approved suppliers on delivery lead time, pricing variance, material rejection rate, and update approved vendor rate cards.',
        'frequency': RoutineWorkItem.FREQUENCY_MONTHLY,
        'priority': Task.PRIORITY_MEDIUM,
        'target_time': 'Last Friday of Month',
        'target_count': 1,
        'unit': 'report',
    },
]


def seed_institutional_routines():
    """Idempotently seeds institutional routine checklist items into PostgreSQL."""
    creator = (
        User.objects.filter(role=User.ROLE_GENERAL_MANAGER, is_active=True).first()
        or User.objects.filter(role=User.ROLE_SUPER_ADMIN, is_active=True).first()
        or User.objects.filter(is_active=True).first()
    )
    if not creator:
        return 0, 0

    created_count = 0
    existing_count = 0
    for entry in INSTITUTIONAL_ROUTINES:
        dept = Department.objects.filter(code__iexact=entry['dept_code']).first()
        if not dept:
            continue

        # Department-wide institutional SOP checklists are shared across the entire department team (assigned_to=None).
        obj, created = RoutineWorkItem.objects.get_or_create(
            title=entry['title'],
            department=dept,
            defaults={
                'description': entry['description'],
                'frequency': entry['frequency'],
                'assigned_to': None,
                'created_by': creator,
                'priority': entry['priority'],
                'target_time': entry['target_time'],
                'target_count': entry['target_count'],
                'unit': entry['unit'],
                'is_active': True,
            },
        )
        if created:
            created_count += 1
        else:
            existing_count += 1
            fields_to_update = []
            if not obj.is_active:
                obj.is_active = True
                fields_to_update.append('is_active')
            if obj.assigned_to is not None and obj.created_by_id == creator.id:
                obj.assigned_to = None
                fields_to_update.append('assigned_to')
            if fields_to_update:
                obj.save(update_fields=fields_to_update)

    return created_count, existing_count


class Command(BaseCommand):
    help = 'Seeds standard institutional Routine Work Checklist items across operational departments.'

    def handle(self, *args, **options):
        created_count, existing_count = seed_institutional_routines()
        self.stdout.write(
            self.style.SUCCESS(
                f'Seeded routine work checklists cleanly: {created_count} created, {existing_count} already existed.'
            )
        )
