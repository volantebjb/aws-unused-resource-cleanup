# Other tools

The licenses come from each project's GitHub page.

## Question

What already cleans up unused AWS resources? Can it be reused? When should a team use it
instead of this repo?

## Tools

| Tool | What it is | License | Fits the 4 checks? |
|---|---|---|---|
| [Cloud Custodian](https://github.com/cloud-custodian/cloud-custodian) (c7n) | A rules engine. You write YAML policies (filter + action). It can run as Lambda functions on a schedule or on events. CNCF project. | Apache-2.0 | Yes, all of them. It has built-in filters for unattached EBS volumes, unused Elastic IPs, snapshot age, tag marks, and "mark for op" (tag now, act later). |
| [aws-nuke](https://github.com/ekristen/aws-nuke) (ekristen fork; the [rebuy-de original](https://github.com/rebuy-de/aws-nuke) is archived) | Deletes **everything** in an account, except what a filter keeps. A CLI, not a Lambda. | MIT | No. It is made to empty sandbox or test accounts, not to clean one resource type in a shared account. |
| [cloud-nuke](https://github.com/gruntwork-io/cloud-nuke) (Gruntwork) | Same idea as aws-nuke. A CLI that deletes all resources of chosen types, with an age filter. | MIT | No. Same reason. Too wide for a production account. |
| [Instance Scheduler on AWS](https://github.com/aws-solutions/instance-scheduler-on-aws) | AWS Solution. Stops and starts EC2 and RDS on a schedule (for example, nights and weekends). | Apache-2.0 | No. It saves cost on resources that are in use. It does not delete unused ones. |
| AWS Trusted Advisor | AWS service. Checks such as "Underutilized Amazon EBS Volumes", "Unassociated Elastic IP Addresses", "Idle Load Balancers", "Amazon RDS Idle DB Instances". | AWS service | It **finds** waste. It does not delete. Most cost checks need a Business or Enterprise support plan. |
| AWS Compute Optimizer | AWS service. Finds idle and over-sized EC2, EBS, Lambda, RDS. Has "idle resource" findings. | AWS service | It finds and recommends. It does not delete. |
| AWS Cost Optimization Hub | AWS service. One list of savings from Compute Optimizer and other sources. | AWS service | Same: it finds, it does not act. |
| Amazon Data Lifecycle Manager (DLM) | AWS service. Creates and **deletes** EBS snapshots and EBS-backed AMIs by a policy (count or age). | AWS service | Partly. It does not touch RDS snapshots or unattached volumes. |
| AWS Backup | AWS service. Backup plans with a retention rule for RDS, EBS, DynamoDB, EFS and more. It deletes recovery points when they expire. | AWS service | Partly. It manages only the backups **it** made. It never deletes a manual RDS snapshot that a person made. |
| RDS automated backups | Built into RDS. The backup retention period (1 to 35 days) deletes automated snapshots. | built in | No. **Manual** RDS snapshots are never deleted by AWS. They stay after the database is gone, and you pay for their storage. The RDS Lambda here fills this gap. |
| Small open-source Lambdas (many GitHub repos and AWS blog posts, for example "delete unattached EBS volumes with Lambda") | One script per resource type. | mixed (MIT, Apache-2.0, often none) | Yes, but most have no dry run, no tag to keep a resource, no tests and no Terraform. |

## Reused

| Item | From | Use |
|---|---|---|
| The idea "tag now, delete later" (a grace period) | Cloud Custodian (`mark-for-op` and `marked-for-op`) | The EBS and Elastic IP Lambdas first tag a resource with the date they saw it unused. They delete it only after N more days. Idea only, no code copied. |
| A keep tag | Cloud Custodian and aws-nuke filters | `cleanup:keep=true` skips a resource. Idea only. |
| "Snapshot before delete" for EBS | Cloud Custodian (`delete` with `skip-snapshot: false`) | The EBS Lambda can take a snapshot before it deletes a volume. Idea only. |
| The IAM audit | The `terraform_status` tag of a Terraform import flow | The audit reads it and compares it with the last use in AWS. |

No code is copied from another project. So no third-party license text is needed in this repo. This repo
uses the MIT license.

## Strengths

- **It is small.** About 1,000 lines of Python with comments, one Lambda per check, plain boto3. A reader can check every
  line in an hour. Cloud Custodian is a large framework with its own policy language and its own
  deploy tool (`c7n-org`, `custodian run`).
- **It is safe by default.** Dry run is on. Terraform does not even give the Lambda the delete permission
  until you turn dry run off. Grace period, keep tag, and an IAM `Deny` for kept resources.
- **It fills the manual RDS snapshot gap** that RDS retention and AWS Backup do not cover.
- **The IAM audit fits a Terraform import flow.** It reads the `terraform_status` tag that the import
  scripts write. No other tool here knows that tag.
- **Everything is tested** with moto (a library that fakes AWS in memory), and the Terraform has plan tests.

## Other choices

| If you need | Use |
|---|---|
| Many resource types, many accounts and regions, or rules that change often | **Cloud Custodian.** It already has hundreds of filters and actions, and multi-account runs. Writing one Lambda per type does not scale past about 5 to 10 checks. |
| To empty a whole sandbox or test account | **aws-nuke** or **cloud-nuke**. |
| To stop dev servers at night | **Instance Scheduler on AWS**. |
| EBS snapshot and AMI retention | **Data Lifecycle Manager**. |
| Backups you plan (RDS, EBS, DynamoDB, EFS) | **AWS Backup** with a retention rule. Then you need fewer manual snapshots at all. |
| To find idle load balancers, idle RDS instances, over-sized EC2 | **Trusted Advisor**, **Compute Optimizer**, **Cost Optimization Hub**. Look at the list by hand: an "idle" load balancer can still be needed (for example, for failover). This repo has no Lambdas for these. |

## Scope

| Lambda | Finds | Action when dry run is off |
|---|---|---|
| `rds-snapshots` | Manual RDS DB snapshots and DB cluster snapshots older than N days | Delete. Always keeps the newest N manual snapshots of each database. Skips snapshots made by AWS Backup. |
| `ebs-volumes` | EBS volumes in state `available` (not attached) | Tag with the first date seen. After the grace period: optional snapshot, then delete. |
| `elastic-ips` | Elastic IPs with no association | Tag with the first date seen. After the grace period: release. |
| `iam-audit` | IAM roles, users, policies that are never used or not used for 90+ days | Report only. It never deletes. Deletion goes through Terraform (remove the code, review the plan, apply). |

Every Lambda posts a report to Slack.
