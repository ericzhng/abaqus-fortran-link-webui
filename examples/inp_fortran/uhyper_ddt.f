C
C     User Subroutine for the Davies-De-Thomas (DDT) Hyperelastic Model.
C
C     This subroutine implements the DDT model for use in Abaqus.
C     The strain energy potential is defined as:
C     U = (A / (2-N)) * [ (I1_bar - 3 + C^2)^(1-N/2) ]
C       + K * (I1_bar - 3)^2
C       + 0.5 * kappa * (J - 1)^2
C
      subroutine uhyper(bi1, bi2, aj, u, ui1, ui2, ui3, temp, noel,
     &                  cmname, incmpflag, numstatev, statev,
     &                  numfieldv, fieldv, fieldvinc, numprops, props)
C
      include 'aba_param.inc'
C
C     ----------------------------------------------------------------
C     SUBROUTINE ARGUMENTS
C     ----------------------------------------------------------------
      character*8 cmname
      integer noel, incmpflag, numstatev, numfieldv, numprops
      double precision bi1, bi2, aj, temp
      double precision fieldv(*), fieldvinc(*), props(*)
      double precision statev(*)
      double precision u
      double precision ui1(3), ui2(6), ui3(6)
C
C     ----------------------------------------------------------------
C     LOCAL VARIABLES
C     ----------------------------------------------------------------
      double precision N, A, C, K, kappa
      double precision shearModulus
      double precision I1_bar, J, Exponent
      double precision U_term1, U_term2, U_term_vol
      integer i
C
C     Constants for readability and precision
      double precision ZERO, HALF, ONE, TWO, THREE, STABILITY_FACTOR
      parameter (ZERO = 0.0D0, HALF = 0.5D0, ONE = 1.0D0, TWO = 2.0D0)
      parameter (THREE = 3.0D0, STABILITY_FACTOR = 25.0D0)
C
C     ================================================================
C     START OF SUBROUTINE
C     ================================================================
C
C     Read Material Properties from props array
      N = props(1)
      A = props(2)
      C = props(3)
      K = props(4)
C
C     Determine bulk modulus, kappa
      if (incmpflag .eq. 1) then
          kappa = ZERO
      else
          kappa = props(5)
      end if
C
C     Check for material stability
      shearModulus = A * C**(-N)
      if (kappa .lt. STABILITY_FACTOR * shearModulus .and.
     &    incmpflag .ne. 1) then
          write(7,*) 'WARNING: Bulk modulus is less than 25 times the',
     &               ' initial shear modulus.'
          write(7,*) 'Initial Shear Modulus (mu_0): ', shearModulus
          write(7,*) 'Bulk Modulus (kappa):         ', kappa
          write(7,*) 'This model may not be suitable for such soft',
     &               ' materials.'
          stop 'Material stability check failed.'
      end if
C
C     Assign invariants
      I1_bar = bi1
      J = aj
C
C     Calculate Strain Energy Potential (U)
      Exponent = ONE - HALF * N
C
C     Volumetric part of the strain energy
      U_term_vol = HALF * kappa * (J - ONE)**2
C
C     Deviatoric part of the strain energy
      U_term1      = HALF * A / Exponent * (I1_bar - THREE + C**2)**Exponent
      U_term2      = K * (I1_bar - THREE)**2
C
      u = U_term1 + U_term2 + U_term_vol
C
C     Calculate First Derivatives of U
C     ui1(1) = dU/dI1_bar
C     ui1(2) = dU/dI2_bar
C     ui1(3) = dU/dJ
      ui1(1) = HALF * A * (I1_bar - THREE + C**2)**(-HALF * N)
     &         + TWO * K * (I1_bar - THREE)
      ui1(2) = ZERO
      ui1(3) = kappa * (J - ONE)
C
C     Calculate Second Derivatives of U
      ui2(1) = -HALF * HALF * A * N * (I1_bar - THREE + C**2)**(-HALF*N - ONE)
     &         + TWO * K
      ui2(2) = ZERO
      ui2(3) = kappa
      ui2(4) = ZERO
      ui2(5) = ZERO
      ui2(6) = ZERO
C
C     Calculate Third Derivatives of U (not required for this model)
      do i = 1, 6
         ui3(i) = ZERO
      end do
C
      return
      end
