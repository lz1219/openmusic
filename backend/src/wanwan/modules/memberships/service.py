from fastapi.concurrency import run_in_threadpool

from wanwan.infrastructure.providers.meting_memberships import (
    ContributionRejected,
    ContributionUnconfirmed,
    MetingContribution,
    MetingMemberships,
)
from wanwan.modules.memberships.models import Platform
from wanwan.modules.memberships.operations import (
    Action,
    MembershipOperations,
    OperationError,
)


class MembershipMutations:
    def __init__(
        self,
        operations: MembershipOperations,
        meting: MetingMemberships,
        sharing_enabled: bool,
    ) -> None:
        self._operations = operations
        self._meting = meting
        self._sharing_enabled = sharing_enabled

    async def change(self, account_id: str, platform: Platform, action: Action) -> None:
        if action == "share" and not self._sharing_enabled:
            raise OperationError(
                "SHARED_MEMBERSHIP_DISABLED", "共享会员功能当前已关闭", 403
            )
        operation = await run_in_threadpool(
            self._operations.begin, account_id, platform, action
        )
        if operation is None:
            return

        reference = None
        try:
            if action == "share":
                reference = await self._meting.contribute(
                    account_id,
                    MetingContribution(
                        platform,
                        operation.provider_name,
                        operation.credential.cookie,
                        operation.credential.revoke_token,
                    ),
                )
            elif operation.remote:
                await self._meting.revoke(account_id, operation.credential.revoke_token)
        except ContributionRejected:
            await run_in_threadpool(self._operations.finish, operation.id, "rejected")
            raise OperationError(
                "MUSIC_SHARE_REJECTED", "音源拒绝了会员操作", 502
            ) from None
        except ContributionUnconfirmed:
            await run_in_threadpool(
                self._operations.finish, operation.id, "unconfirmed"
            )
            raise OperationError(
                "MUSIC_SHARE_UNCONFIRMED", "音源未确认会员操作，等待对账"
            ) from None
        await run_in_threadpool(
            self._operations.finish, operation.id, "succeeded", reference
        )
